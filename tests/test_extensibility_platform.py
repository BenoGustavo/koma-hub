from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from komahub.config import Settings
from komahub.main import create_app

REPO_PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def _make_png(path: Path, color=(40, 90, 180)) -> Path:
    img = Image.new("RGB", (600, 900), (255, 255, 255))
    ImageDraw.Draw(img).rectangle([60, 60, 540, 840], fill=color, outline=(0, 0, 0), width=5)
    img.save(path, format="PNG")
    return path


def test_plugin_settings_ui_and_cli_jsonrpc_subprocess_adapter(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    shutil.copy2(REPO_PLUGINS / "example_local_folder.py", plugins_dir / "example_local_folder.py")

    # Create a real isolated CLI/JSON-RPC plugin (.plugin.json + worker script)
    sample_page = _make_png(tmp_path / "cli_page_001.png")
    worker_py = plugins_dir / "my_cli_worker.py"
    worker_py.write_text(
        f"""
import json, sys
req = json.loads(sys.stdin.read())
act = req.get("action")
tag = req.get("config", {{}}).get("custom_tag", "default")
if act == "search":
    print(json.dumps({{"items": [{{"work_id": "w1", "title": f"CLI Manga [{{tag}}]", "author": "Subprocess"}}]}}))
elif act == "list_chapters":
    print(json.dumps({{"chapters": [{{"chapter_id": "c1", "number": "1", "title": "Cap CLI", "format_hint": "PNG"}}]}}))
elif act == "fetch_chapter":
    print(json.dumps({{"pages": [{{"filename": "001.png", "local_path": {str(sample_page)!r}}}]}}))
""".strip(),
        encoding="utf-8",
    )
    (plugins_dir / "my_cli.plugin.json").write_text(
        json.dumps(
            {
                "id": "my_cli_adapter",
                "name": "Conector CLI Isolado",
                "version": "1.0.0",
                "command": ["{python}", "my_cli_worker.py"],
                "config_schema": [
                    {"key": "custom_tag", "label": "Tag Customizada", "type": "text", "default": "v1"}
                ],
            }
        ),
        encoding="utf-8",
    )

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=plugins_dir)
    app = create_app(settings)
    client = TestClient(app)

    # 1. Verify CLI plugin discovered with runtime="cli_jsonrpc"
    plist = client.get("/api/plugins").json()
    assert plist["errors"] == []
    cli_manifest = next(c for c in plist["connectors"] if c["id"] == "my_cli_adapter")
    assert cli_manifest["runtime"] == "cli_jsonrpc"
    assert cli_manifest["config_schema"][0]["key"] == "custom_tag"

    # 2. Save per-plugin settings via API and verify the subprocess receives the updated config!
    upd = client.put("/api/plugins/my_cli_adapter/settings", json={"settings": {"custom_tag": "E-INK-PRO"}})
    assert upd.status_code == 200
    assert upd.json()["values"]["custom_tag"] == "E-INK-PRO"

    srch = client.get("/api/plugins/my_cli_adapter/search?q=test")
    assert srch.status_code == 200
    assert srch.json()[0]["title"] == "CLI Manga [E-INK-PRO]"

    chs = client.get("/api/plugins/my_cli_adapter/chapters", params={"work_id": "w1"}).json()
    assert len(chs) == 1

    imp = client.post(
        "/api/plugins/import",
        json={
            "connector_id": "my_cli_adapter",
            "work_id": "w1",
            "work_title": "CLI Manga",
            "chapters": chs,
        },
    )
    assert imp.status_code == 200
    assert imp.json()["chapters"][0]["page_count"] == 1

    # 3. Verify LocalInboxPlugin honors custom inbox_dir configured via UI settings!
    custom_inbox = tmp_path / "MyCustomDownloads"
    (custom_inbox / "Obra Custom" / "Cap 01").mkdir(parents=True)
    _make_png(custom_inbox / "Obra Custom" / "Cap 01" / "001.png")

    client.put("/api/plugins/local_inbox_example/settings", json={"settings": {"inbox_dir": str(custom_inbox)}})
    inbox_works = client.get("/api/plugins/local_inbox_example/search?q=Custom").json()
    assert len(inbox_works) == 1 and inbox_works[0]["title"] == "Obra Custom"


def test_user_plugin_repository_index_sha256_install_and_uninstall(tmp_path: Path):
    # Create a local repository directory with a sample plugin + valid SHA-256 index.json
    repo_dir = tmp_path / "external_repo"
    repo_dir.mkdir()
    plugin_code = """
from komahub.connectors.base import BaseConnector, ConnectorDownloadResult, PluginManifest

class RepoDemoConnector(BaseConnector):
    manifest = PluginManifest(id="repo_demo", name="Repo Demo Plugin", version="2.0.0")
    async def search(self, query: str, page: int = 1): return []
    async def list_chapters(self, work_id: str): return []
    async def fetch_chapter(self, work_id: str, chapter_id: str): return ConnectorDownloadResult()
""".strip().encode("utf-8")
    (repo_dir / "repo_demo.py").write_bytes(plugin_code)
    good_sha = hashlib.sha256(plugin_code).hexdigest()

    index_path = repo_dir / "index.json"
    index_path.write_text(
        json.dumps(
            {
                "name": "Meu Repositório Local",
                "description": "Test repo",
                "plugins": [
                    {
                        "id": "repo_demo",
                        "name": "Repo Demo Plugin",
                        "version": "2.0.0",
                        "kind": "python",
                        "entry_url": "repo_demo.py",
                        "sha256": good_sha,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    client = TestClient(app)

    # Register repo
    r_add = client.post("/api/plugin-repos", json={"name": "Repo Teste", "url": str(index_path)})
    assert r_add.status_code == 201
    repo_id = r_add.json()["id"]

    # Browse catalog
    cat = client.get(f"/api/plugin-repos/{repo_id}/catalog").json()
    assert len(cat["plugins"]) == 1
    p_item = cat["plugins"][0]
    assert p_item["installed"] is False

    # Tampered SHA-256 MUST be rejected!
    bad_inst = client.post(
        "/api/plugin-repos/install",
        json={"id": p_item["id"], "entry_url": p_item["entry_url"], "kind": "python", "sha256": "0" * 64},
    )
    assert bad_inst.status_code == 400

    # Valid SHA-256 installs cleanly and loads dynamically
    ok_inst = client.post(
        "/api/plugin-repos/install",
        json={"id": p_item["id"], "entry_url": p_item["entry_url"], "kind": "python", "sha256": good_sha},
    )
    assert ok_inst.status_code == 200
    assert any(c["id"] == "repo_demo" for c in ok_inst.json()["connectors"])

    # Uninstall cleanly
    uninst = client.delete("/api/plugins/installed/repo_demo.py")
    assert uninst.status_code == 200
    assert not any(c["id"] == "repo_demo" for c in uninst.json()["connectors"])


def test_watch_automation_auto_convert_and_auto_copy(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    client = TestClient(app)

    # Create USB destination target
    usb_dir = tmp_path / "AutoUSB"
    usb_dir.mkdir()
    tgt = client.post("/api/targets", json={"name": "Kobo Auto", "path": str(usb_dir)}).json()

    # Configure custom watch folder with auto_convert=True + auto_copy_target_id
    custom_watch = tmp_path / "ExternalAppDownloads"
    custom_watch.mkdir()

    put_cfg = client.put(
        "/api/watch/automation",
        json={
            "enabled": False,
            "folder_path": str(custom_watch),
            "interval_seconds": 15,
            "auto_convert": True,
            "preset_id": "kobo_colour",
            "output_format": "kepub",
            "auto_copy_target_id": tgt["id"],
        },
    )
    assert put_cfg.status_code == 200

    # Drop a CBZ into the watched folder
    cbz_path = custom_watch / "AutoManga - Cap 01.cbz"
    with zipfile.ZipFile(cbz_path, "w") as zf:
        tmp_img = _make_png(tmp_path / "auto_p1.png")
        zf.write(tmp_img, arcname="001.png")

    # Trigger automated scan + synchronous post-import conversion & USB copy
    scan = client.post("/api/watch/scan?sync_convert=true", json={})
    assert scan.status_code == 200
    data = scan.json()
    assert data["imported_count"] == 1
    assert len(data["auto_export_ids"]) == 1
    assert len(data["auto_copied_files"]) == 1
    assert Path(data["auto_copied_files"][0]).exists()
    assert data["auto_copied_files"][0].endswith(".kepub.epub")
