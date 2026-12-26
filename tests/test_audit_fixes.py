from __future__ import annotations

import asyncio
import io
import zipfile
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from komahub.config import Settings
from komahub.db import Database
from komahub.main import create_app
from komahub.models import OpdsImportRequest
from komahub.services import opds_client
from komahub.services.importer import parse_comic_info_bytes


def _png_bytes(w: int = 120, h: int = 180, color: tuple[int, int, int] = (200, 210, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_cbz(path: Path, pages: int = 2, extra_entries: dict[str, bytes] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(1, pages + 1):
            zf.writestr(f"{i:03d}.png", _png_bytes(color=(100 + i * 20, 140, 180)))
        if extra_entries:
            for name, payload in extra_entries.items():
                zf.writestr(name, payload)
    return path


def test_lan_clients_are_blocked_from_admin_disk_plugin_and_backup_routes(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    cbz = _make_cbz(tmp_path / "Sample - Cap 01.cbz")

    with TestClient(app, client=("192.168.1.50", 54321)) as lan:
        # Plugin RCE & repo routes
        assert lan.post("/api/plugins/reload").status_code == 403
        assert lan.post("/api/plugin-repos", json={"name": "Evil", "url": "http://127.0.0.1/i.json"}).status_code == 403
        assert lan.delete("/api/plugin-repos/1").status_code == 403
        assert lan.get("/api/plugin-repos/1/catalog").status_code == 403
        assert (
            lan.post(
                "/api/plugin-repos/install",
                json={"id": "evil", "entry_url": "http://127.0.0.1/evil.py", "kind": "python"},
            ).status_code
            == 403
        )
        assert lan.delete("/api/plugins/installed/evil.py").status_code == 403
        assert lan.get("/api/plugins/local_inbox_example/settings").status_code == 403
        assert lan.put("/api/plugins/local_inbox_example/settings", json={"settings": {}}).status_code == 403

        # Disk read/write & backup routes
        assert lan.get("/api/backup/export").status_code == 403
        assert lan.post("/api/exports/copy", json={"export_ids": [1], "destination_path": str(tmp_path)}).status_code == 403
        assert lan.post("/api/import/local/inspect", json={"path": str(cbz)}).status_code == 403
        assert lan.post("/api/import/local", json={"path": str(cbz)}).status_code == 403
        assert lan.post("/api/import/local/async", json={"path": str(cbz)}).status_code == 403
        assert lan.put("/api/watch/automation", json={"enabled": True, "folder_path": str(tmp_path)}).status_code == 403
        assert lan.post("/api/watch/scan", json={"folder_path": str(tmp_path)}).status_code == 403

        # OPDS feed remains accessible on LAN (e-reader use case)
        assert lan.get("/opds").status_code == 200


def test_plugin_password_settings_masked_on_get_and_preserved_on_blank_put(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    (plugins_dir / "secret_conn.py").write_text(
        """
from komahub.connectors.base import BaseConnector, ConnectorDownloadResult, PluginConfigField, PluginManifest

class SecretConn(BaseConnector):
    manifest = PluginManifest(
        id="secret_conn",
        name="Secret Conn",
        version="1.0.0",
        description="Test secret masking",
        config_schema=[
            PluginConfigField(key="base_url", label="URL", type="text", default="http://localhost"),
            PluginConfigField(key="api_key", label="API Key", type="password", default=""),
        ],
    )
    async def search(self, query: str, page: int = 1): return []
    async def list_chapters(self, work_id: str): return []
    async def fetch_chapter(self, work_id: str, chapter_id: str): return ConnectorDownloadResult()
""",
        encoding="utf-8",
    )

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=plugins_dir)
    app = create_app(settings)
    with TestClient(app) as client:
        r_put = client.put(
            "/api/plugins/secret_conn/settings",
            json={"settings": {"base_url": "http://example.local", "api_key": "super-secret-123"}},
        )
        assert r_put.status_code == 200
        assert r_put.json()["values"]["api_key"] == ""
        assert "api_key" in r_put.json()["configured_secrets"]

        r_get = client.get("/api/plugins/secret_conn/settings")
        assert r_get.status_code == 200
        assert r_get.json()["values"]["api_key"] == ""
        assert "api_key" in r_get.json()["configured_secrets"]

        # Updating another field with blank password keeps stored secret intact
        r_put2 = client.put(
            "/api/plugins/secret_conn/settings",
            json={"settings": {"base_url": "http://updated.local", "api_key": ""}},
        )
        assert r_put2.status_code == 200
        assert app.state.db.get_plugin_settings("secret_conn")["api_key"] == "super-secret-123"


def test_local_inbox_plugin_blocks_path_traversal(tmp_path: Path):
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("do-not-read", encoding="utf-8")
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)

    repo_plugins = Path(__file__).resolve().parents[1] / "plugins"
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=repo_plugins)
    app = create_app(settings)
    with TestClient(app) as client:
        client.put("/api/plugins/local_inbox_example/settings", json={"settings": {"inbox_dir": str(inbox)}})
        conn = app.state.registry.get("local_inbox_example")
        assert conn is not None

        assert asyncio.run(conn.list_chapters("..")) == []
        try:
            asyncio.run(conn.fetch_chapter("..", "secret.txt"))
            raise AssertionError("Expected ValueError on path traversal")
        except ValueError:
            pass


def test_kosync_rejects_missing_or_wrong_credentials(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.post("/kosync/users/create", json={"username": "alice", "password": "correct-hash"}).status_code == 201

        assert client.get("/kosync/users/auth").status_code == 401
        assert client.get("/kosync/users/auth", headers={"x-auth-user": "alice", "x-auth-key": "wrong-hash"}).status_code == 401
        assert (
            client.put(
                "/kosync/syncs/progress",
                headers={"x-auth-user": "alice", "x-auth-key": "wrong-hash"},
                json={"document": "doc1", "progress": "1", "percentage": 0.5},
            ).status_code
            == 401
        )
        assert (
            client.get(
                "/kosync/syncs/progress/doc1",
                headers={"x-auth-user": "alice", "x-auth-key": "wrong-hash"},
            ).status_code
            == 401
        )
        assert client.get("/kosync/users/auth", headers={"x-auth-user": "alice", "x-auth-key": "correct-hash"}).status_code == 200


def test_opds_client_browse_and_import_with_mock_http(tmp_path: Path, monkeypatch):
    cbz_bytes = _make_cbz(tmp_path / "remote.cbz", pages=2).read_bytes()
    feed_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Remote OPDS</title>
  <entry>
    <id>urn:book:1</id>
    <title>Mock OPDS Manga - Cap 01</title>
    <author><name>Sensei</name></author>
    <summary>Resumo</summary>
    <link rel="http://opds-spec.org/acquisition" href="/files/ch1.cbz" type="application/vnd.comicbook+zip"/>
  </entry>
</feed>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/opds":
            return httpx.Response(200, content=feed_xml, headers={"content-type": "application/atom+xml"})
        if request.url.path == "/files/ch1.cbz":
            return httpx.Response(200, content=cbz_bytes, headers={"content-type": "application/vnd.comicbook+zip"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        opds_client.httpx,
        "AsyncClient",
        lambda *args, **kwargs: real_async_client(*args, transport=transport, **kwargs),
    )

    browsed = asyncio.run(opds_client.browse_opds_url("http://opds.local/opds"))
    assert browsed.title == "Remote OPDS"
    assert len(browsed.entries) == 1
    dl_url = browsed.entries[0].acquisition_links[0].href
    assert dl_url == "http://opds.local/files/ch1.cbz"

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    settings.ensure_directories()
    db = Database(settings.db_path)
    imported = asyncio.run(
        opds_client.import_from_opds(
            settings,
            db,
            OpdsImportRequest(
                download_url=dl_url,
                series_title="Mock OPDS Manga",
                chapter_number="1",
                author="Sensei",
                summary="Resumo",
            ),
        )
    )
    assert imported["series"]["title"] == "Mock OPDS Manga"
    assert imported["series"]["author"] == "Sensei"
    assert imported["chapter"]["page_count"] == 2


def test_comic_info_parses_default_xml_namespace():
    xml_bytes = b"""<?xml version="1.0" encoding="utf-8"?>
<ComicInfo xmlns="http://anansi-project.github.io/docs/comicinfo/schemas/v2.0">
  <Series>Berserk</Series>
  <Title>The Black Swordsman</Title>
  <Number>1</Number>
  <Volume>01</Volume>
  <Writer>Kentaro Miura</Writer>
  <Genre>Dark Fantasy, Action</Genre>
  <Manga>YesAndRightToLeft</Manga>
</ComicInfo>"""
    meta = parse_comic_info_bytes(xml_bytes)
    assert meta["series"] == "Berserk"
    assert meta["title"] == "The Black Swordsman"
    assert meta["number"] == "1"
    assert meta["volume"] == "01"
    assert meta["author"] == "Kentaro Miura"
    assert meta["tags"] == ["Dark Fantasy", "Action"]
    assert meta["reading_direction"] == "rtl"


def test_delete_cleans_volume_covers_and_opds_cache_and_watch_reimports_after_delete(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    watch_cbz = _make_cbz(settings.watch_dir / "CleanupTest - Vol. 01.cbz", pages=2)

    with TestClient(app) as client:
        scan1 = client.post("/api/watch/scan", json={})
        assert scan1.status_code == 200
        assert scan1.json()["imported_count"] == 1
        sid = scan1.json()["imported"][0]["series_id"]
        cid = scan1.json()["imported"][0]["chapter_ids"][0]

        # Populate dynamic OPDS cache and volume cover
        dl = client.get(f"/opds/preset/koreader/download/chapter/{cid}")
        assert dl.status_code == 200
        cached_files = list(settings.opds_cache_dir.glob(f"*/ch_{cid}.*"))
        assert len(cached_files) >= 1

        vol_cov = client.post(
            f"/api/series/{sid}/volumes/01/cover/from-page",
            json={"chapter_id": cid, "page_index": 0},
        )
        assert vol_cov.status_code == 200
        assert list(settings.covers_dir.glob(f"series_{sid}_vol_*"))

        # Delete series -> volume cover + OPDS cache must be cleaned up
        assert client.delete(f"/api/series/{sid}").status_code == 200
        assert list(settings.covers_dir.glob(f"series_{sid}_vol_*")) == []
        assert list(settings.opds_cache_dir.glob(f"*/ch_{cid}.*")) == []

        # Re-scanning the watch folder after deleting the series must re-import it
        assert watch_cbz.exists()
        scan2 = client.post("/api/watch/scan", json={})
        assert scan2.status_code == 200
        assert scan2.json()["imported_count"] == 1


def test_opds_pse_skips_macosx_and_cbz_list_is_recursive(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)

    nested_dir = tmp_path / "kindle"
    nested_cbz = _make_cbz(
        nested_dir / "mangas" / "NestedSeries - Vol 01.cbz",
        pages=2,
        extra_entries={"__MACOSX/._001.png": b"not-a-valid-png"},
    )

    with TestClient(app) as client:
        # Recursive list under parent directory finds nested CBZ
        listed = client.get("/api/bubbles/cbz/list", params={"dir": str(nested_dir)})
        assert listed.status_code == 200
        assert [it["name"] for it in listed.json()["items"]] == ["NestedSeries - Vol 01.cbz"]

        # Create a managed CBZ export record pointing to the CBZ with __MACOSX entry
        imp = client.post("/api/import/local", json={"path": str(nested_cbz)})
        assert imp.status_code == 200
        sid = imp.json()["series"]["id"]
        exp = app.state.db.create_export(
            series_id=sid,
            title="MacZip",
            fmt="cbz",
            preset_id="koreader",
            file_path=str(nested_cbz),
            file_size=nested_cbz.stat().st_size,
            original_size=nested_cbz.stat().st_size,
            kosync_hash="abc",
            page_count=2,
            chapter_ids=[],
        )
        # Page 0 must stream real 001.png (not crash on __MACOSX/._001.png)
        p0 = client.get(f"/opds/pse/export/{exp['id']}/page/0")
        assert p0.status_code == 200
        assert p0.headers["content-type"] == "image/jpeg"
        assert client.get(f"/opds/pse/export/{exp['id']}/page/2").status_code == 404


def test_batch_auto_fetch_volume_covers_from_mangadex(tmp_path: Path, monkeypatch):
    from komahub.services import metadata as metadata_mod

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)

    vol1_cbz = _make_cbz(tmp_path / "Tokyo Ghoul Vol. 01.cbz", pages=2)
    vol2_cbz = _make_cbz(tmp_path / "Tokyo Ghoul Vol. 02.cbz", pages=2)
    cover_ptbr = _png_bytes(300, 450, (220, 40, 40))
    cover_ja_v1 = _png_bytes(300, 450, (40, 40, 220))
    cover_ja_v2 = _png_bytes(300, 450, (40, 200, 80))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.mangadex.org" and request.url.path == "/manga":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "spinoff-re",
                            "attributes": {"title": {"ja-ro": "Tokyo Ghoul:re"}, "altTitles": []},
                        },
                        {
                            "id": "main-tg",
                            "attributes": {
                                "title": {"ja-ro": "Toukyou Ghoul"},
                                "altTitles": [{"en": "Tokyo Ghoul"}],
                                "publicationDemographic": "seinen",
                                "lastVolume": "14",
                            },
                        },
                    ]
                },
            )
        if request.url.host == "api.mangadex.org" and request.url.path == "/cover":
            return httpx.Response(
                200,
                json={
                    "total": 3,
                    "data": [
                        {"attributes": {"volume": "1", "locale": "ja", "fileName": "v1_ja.png"}},
                        {"attributes": {"volume": "1", "locale": "pt-br", "fileName": "v1_ptbr.png"}},
                        {"attributes": {"volume": "2", "locale": "ja", "fileName": "v2_ja.png"}},
                    ],
                },
            )
        if request.url.host == "uploads.mangadex.org":
            if request.url.path.endswith("/main-tg/v1_ptbr.png"):
                return httpx.Response(200, content=cover_ptbr, headers={"content-type": "image/png"})
            if request.url.path.endswith("/main-tg/v1_ja.png"):
                return httpx.Response(200, content=cover_ja_v1, headers={"content-type": "image/png"})
            if request.url.path.endswith("/main-tg/v2_ja.png"):
                return httpx.Response(200, content=cover_ja_v2, headers={"content-type": "image/png"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        metadata_mod.httpx,
        "AsyncClient",
        lambda *args, **kwargs: real_async_client(*args, transport=transport, **kwargs),
    )

    with TestClient(app) as client:
        r1 = client.post("/api/import/local", json={"path": str(vol1_cbz), "series_title": "Tokyo Ghoul", "volume": "01"})
        assert r1.status_code == 200
        sid = r1.json()["series"]["id"]
        r2 = client.post(
            "/api/import/local",
            json={"path": str(vol2_cbz), "series_id": sid, "volume": "02"},
        )
        assert r2.status_code == 200

        res = client.post(f"/api/series/{sid}/volumes/covers/auto-fetch", json={"overwrite_existing": False})
        assert res.status_code == 200
        body = res.json()
        assert body["matched_title"] == "Toukyou Ghoul"
        assert body["updated_count"] == 2
        assert body["skipped_count"] == 0
        assert body["not_found_volumes"] == []
        assert all(v["has_custom_cover"] for v in body["volumes_data"]["volumes"])

        # Vol. 01 must have picked the red pt-br cover over blue ja
        cov1_resp = client.get(f"/api/series/{sid}/volumes/01/cover")
        assert cov1_resp.status_code == 200
        with Image.open(io.BytesIO(cov1_resp.content)) as im:
            r_px, g_px, b_px = im.convert("RGB").getpixel((im.width // 2, im.height // 2))
            assert r_px > 180 and b_px < 80

        # Second call with overwrite_existing=False skips already covered volumes
        res2 = client.post(f"/api/series/{sid}/volumes/covers/auto-fetch", json={"overwrite_existing": False})
        assert res2.status_code == 200
        assert res2.json()["updated_count"] == 0
        assert res2.json()["skipped_count"] == 2

        # With overwrite_existing=True re-applies both
        res3 = client.post(f"/api/series/{sid}/volumes/covers/auto-fetch", json={"overwrite_existing": True})
        assert res3.status_code == 200
        assert res3.json()["updated_count"] == 2
