from __future__ import annotations

import io
import shutil
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from komahub.config import Settings
from komahub.main import create_app

REPO_PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def _png_bytes(color=(100, 150, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 450), color).save(buf, format="PNG")
    return buf.getvalue()


def test_dynamic_plugin_loading_error_isolation_and_import(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    shutil.copy2(REPO_PLUGINS / "example_local_folder.py", plugins_dir / "example_local_folder.py")
    # Drop an intentionally broken plugin to verify isolation
    (plugins_dir / "broken_plugin.py").write_text("raise RuntimeError('plugin quebrado')\n", encoding="utf-8")

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=plugins_dir)
    app = create_app(settings)
    client = TestClient(app)

    # Plugins endpoint lists built-in + example plugin AND cleanly reports the broken file
    r = client.get("/api/plugins")
    assert r.status_code == 200
    body = r.json()
    ids = {c["id"] for c in body["connectors"]}
    assert "internet_archive_comics" in ids
    assert "local_inbox_example" in ids
    assert any(e["file"] == "broken_plugin.py" for e in body["errors"])

    # Put a sample manga inside data/inbox/ so the decoupled LocalInboxPlugin finds & imports it
    inbox_ch = settings.data_dir / "inbox" / "Manga Demo" / "Cap 01"
    inbox_ch.mkdir(parents=True)
    (inbox_ch / "001.png").write_bytes(_png_bytes((20, 20, 20)))
    (inbox_ch / "002.png").write_bytes(_png_bytes((60, 60, 60)))

    search_res = client.get("/api/plugins/local_inbox_example/search?q=Demo")
    assert search_res.status_code == 200
    works = search_res.json()
    assert len(works) == 1
    assert works[0]["work_id"] == "Manga Demo"

    ch_res = client.get("/api/plugins/local_inbox_example/chapters", params={"work_id": "Manga Demo"})
    assert ch_res.status_code == 200
    chapters = ch_res.json()
    assert len(chapters) == 1

    imp_res = client.post(
        "/api/plugins/import",
        json={
            "connector_id": "local_inbox_example",
            "work_id": "Manga Demo",
            "work_title": "Manga Demo",
            "chapters": chapters,
        },
    )
    assert imp_res.status_code == 200
    assert imp_res.json()["series"]["title"] == "Manga Demo"
    assert imp_res.json()["chapters"][0]["page_count"] == 2


def test_multipart_upload_and_web_ui_serving(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    client = TestClient(app)

    # Web UI assets
    assert client.get("/api/health").status_code == 200
    assert "KomaHub" in client.get("/").text
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200

    # Upload raw PNG pages directly
    files = [
        ("files", ("01.png", _png_bytes((10, 10, 10)), "image/png")),
        ("files", ("02.png", _png_bytes((30, 30, 30)), "image/png")),
    ]
    up = client.post(
        "/api/import/upload",
        files=files,
        data={"series_title": "Upload Direto", "chapter_number": "1"},
    )
    assert up.status_code == 200
    series_id = up.json()["series"]["id"]
    chapter_id = up.json()["chapters"][0]["id"]

    # Cover & page preview endpoints work
    assert client.get(f"/api/series/{series_id}/cover").status_code == 200
    pages = client.get(f"/api/chapters/{chapter_id}/pages").json()
    assert pages["count"] == 2
    assert client.get(pages["pages"][0]["url"]).status_code == 200

    # Upload CBZ with ComicInfo.xml
    cbz_buf = io.BytesIO()
    with zipfile.ZipFile(cbz_buf, "w") as zf:
        zf.writestr("001.png", _png_bytes())
        zf.writestr(
            "ComicInfo.xml",
            "<ComicInfo><Series>CBZ Meta</Series><Writer>Autora Y</Writer><Number>5</Number></ComicInfo>",
        )
    up_cbz = client.post(
        "/api/import/upload",
        files=[("files", ("cap5.cbz", cbz_buf.getvalue(), "application/vnd.comicbook+zip"))],
    )
    assert up_cbz.status_code == 200
    assert up_cbz.json()["series"]["title"] == "CBZ Meta"
    assert up_cbz.json()["series"]["author"] == "Autora Y"
    assert up_cbz.json()["chapters"][0]["number"] == "5"
