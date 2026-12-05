from __future__ import annotations

import io
import json
import re
import time
import zipfile
from pathlib import Path

import py7zr
from fastapi.testclient import TestClient
from PIL import Image

from komahub.config import Settings
from komahub.main import create_app


def _png_bytes(w: int = 500, h: int = 750, color: tuple[int, int, int] = (90, 130, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _create_cbz(path: Path, pages: int = 2) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(1, pages + 1):
            zf.writestr(f"{i:03d}.png", _png_bytes(480, 720, (30 * i, 90, 150)))
    return path


def test_libraries_categories_filters_and_reading_lists(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        # Create second library & category
        lib2 = client.post(
            "/api/libraries",
            json={"name": "Webtoons", "description": "Verticais", "default_direction": "ltr"},
        )
        assert lib2.status_code == 201
        lib2_id = lib2.json()["id"]

        cat = client.post("/api/categories", json={"name": "Favoritos", "color": "#f97316"})
        assert cat.status_code == 201
        cat_id = cat.json()["id"]

        # Import two series
        cbz1 = _create_cbz(tmp_path / "Alpha - Cap 01.cbz", pages=2)
        cbz2 = _create_cbz(tmp_path / "Zeta - Cap 01.cbz", pages=2)
        r1 = client.post("/api/import/local", json={"path": str(cbz1), "series_title": "Alpha"})
        r2 = client.post("/api/import/local", json={"path": str(cbz2), "series_title": "Zeta"})
        assert r1.status_code == 200 and r2.status_code == 200
        s1_id = r1.json()["series"]["id"]
        c1_id = r1.json()["chapters"][0]["id"]
        s2_id = r2.json()["series"]["id"]

        # Move Zeta to library 2 and set status=ongoing; tag Alpha into category Favoritos
        p2 = client.patch(f"/api/series/{s2_id}", json={"library_id": lib2_id, "status": "ongoing"})
        assert p2.status_code == 200
        assert p2.json()["library_id"] == lib2_id
        assert p2.json()["status"] == "ongoing"

        sc = client.put(f"/api/series/{s1_id}/categories", json={"category_ids": [cat_id]})
        assert sc.status_code == 200
        assert sc.json()["categories"] == [cat_id]

        # Test library, category, status, and sort filters
        by_lib2 = client.get(f"/api/series?library_id={lib2_id}").json()
        assert [s["title"] for s in by_lib2] == ["Zeta"]

        by_cat = client.get(f"/api/series?category_id={cat_id}").json()
        assert [s["title"] for s in by_cat] == ["Alpha"]

        by_status = client.get("/api/series?status=ongoing").json()
        assert [s["title"] for s in by_status] == ["Zeta"]

        sorted_desc = client.get("/api/series?sort=title_desc").json()
        assert [s["title"] for s in sorted_desc] == ["Zeta", "Alpha"]

        # Reading Lists: create, add 2 items, reorder, and check OPDS feeds
        rl = client.post("/api/reading-lists", json={"name": "Ordem Cronológica", "description": "Saga 1"})
        assert rl.status_code == 201
        rl_id = rl.json()["id"]

        rl = client.post(f"/api/reading-lists/{rl_id}/items", json={"series_id": s1_id, "chapter_id": c1_id, "note": "Início"})
        assert rl.status_code == 200
        rl = client.post(f"/api/reading-lists/{rl_id}/items", json={"series_id": s2_id, "note": "Continuação"})
        assert rl.status_code == 200
        items = rl.json()["items"]
        assert len(items) == 2

        reordered = client.put(
            f"/api/reading-lists/{rl_id}/reorder",
            json={"item_ids": [items[1]["id"], items[0]["id"]]},
        )
        assert reordered.status_code == 200
        assert [it["series_id"] for it in reordered.json()["items"]] == [s2_id, s1_id]

        # OPDS Categories & Reading Lists feeds
        assert "Favoritos" in client.get("/opds/categories").text
        assert "Alpha" in client.get(f"/opds/categories/{cat_id}").text
        assert "Ordem Cronológica" in client.get("/opds/reading-lists").text
        assert "Zeta" in client.get(f"/opds/reading-lists/{rl_id}").text


def test_multi_user_profiles_read_toggle_covers_stats_and_backup(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        cbz1 = _create_cbz(tmp_path / "Hero - Cap 01.cbz", pages=3)
        cbz2 = _create_cbz(tmp_path / "Hero - Cap 02.cbz", pages=4)
        r1 = client.post("/api/import/local", json={"path": str(cbz1), "series_title": "Hero"})
        s_id = r1.json()["series"]["id"]
        ch1_id = r1.json()["chapters"][0]["id"]
        r2 = client.post("/api/import/local", json={"path": str(cbz2), "series_id": s_id})
        ch2_id = r2.json()["chapters"][0]["id"]

        # Create second local profile
        prof2 = client.post("/api/profiles", json={"name": "Visitante", "color": "#22c55e"})
        assert prof2.status_code == 201
        p2_id = prof2.json()["id"]

        h_p1 = {"X-KomaHub-Profile": "1"}
        h_p2 = {"X-KomaHub-Profile": str(p2_id)}

        # Profile 1 marks ch1 read -> series becomes "reading"
        assert client.post(f"/api/chapters/{ch1_id}/read", json={"read": True}, headers=h_p1).status_code == 200
        s_p1 = client.get(f"/api/series/{s_id}", headers=h_p1).json()
        assert s_p1["read_status"] == "reading"
        assert s_p1["read_chapters_count"] == 1

        # Profile 1 marks entire series read -> "completed"
        assert client.post(f"/api/series/{s_id}/read", json={"read": True}, headers=h_p1).status_code == 200
        s_p1 = client.get(f"/api/series/{s_id}", headers=h_p1).json()
        assert s_p1["read_status"] == "completed"
        assert s_p1["read_chapters_count"] == 2

        # Profile 2 is completely isolated ("unread")
        s_p2 = client.get(f"/api/series/{s_id}", headers=h_p2).json()
        assert s_p2["read_status"] == "unread"
        assert s_p2["read_chapters_count"] == 0

        # Filter by read_status per profile
        assert len(client.get("/api/series?read_status=completed", headers=h_p1).json()) == 1
        assert len(client.get("/api/series?read_status=completed", headers=h_p2).json()) == 0
        assert len(client.get("/api/series?read_status=unread", headers=h_p2).json()) == 1

        # Profile 2 reads 2 pages of chapter 2 -> stats reflect it independently
        prog = client.put(
            "/api/progress",
            json={"series_id": s_id, "chapter_id": ch2_id, "page_index": 1, "total_pages": 4, "mode": "rtl"},
            headers=h_p2,
        )
        assert prog.status_code == 200
        st_p2 = client.get("/api/stats", headers=h_p2).json()
        assert st_p2["total_pages_read"] >= 2
        assert st_p2["active_days"] >= 1
        assert len(st_p2["daily"]) >= 1
        assert len(st_p2["recent_history"]) >= 1

        # Custom Cover Upload & Set Page as Cover
        up_cov = client.post(
            f"/api/series/{s_id}/cover/upload",
            files={"file": ("cover.png", _png_bytes(300, 450, (200, 60, 60)), "image/png")},
        )
        assert up_cov.status_code == 200
        assert up_cov.json()["has_cover"] is True
        assert client.get(f"/api/series/{s_id}/cover").status_code == 200

        fp_cov = client.post(f"/api/series/{s_id}/cover/from-page", json={"chapter_id": ch1_id, "page_index": 0})
        assert fp_cov.status_code == 200
        assert fp_cov.json()["has_cover"] is True

        # Recent Updates Timeline
        updates = client.get("/api/updates/recent?limit=10").json()
        assert len(updates) == 2

        # Full Library Backup ZIP
        bak = client.get("/api/backup/export")
        assert bak.status_code == 200
        assert bak.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(bak.content), "r") as zf:
            names = set(zf.namelist())
            assert "komahub.db" in names
            assert "metadata_snapshot.json" in names
            assert zf.read("komahub.db").startswith(b"SQLite format 3\x00")
            snap = json.loads(zf.read("metadata_snapshot.json").decode("utf-8"))
            assert len(snap["profiles"]) == 2
            assert len(snap["series"]) == 1


def test_opds_pse_streaming_chapters_and_exports(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        cbz = _create_cbz(tmp_path / "StreamManga - Cap 01.cbz", pages=3)
        res = client.post("/api/import/local", json={"path": str(cbz), "series_title": "StreamManga"})
        s_id = res.json()["series"]["id"]
        ch_id = res.json()["chapters"][0]["id"]

        conv = client.post(
            "/api/convert",
            json={"series_id": s_id, "chapter_ids": [ch_id], "output_format": "cbz", "preset_id": "koreader"},
        )
        assert conv.status_code == 201
        exp_id = conv.json()["id"]

        xml = client.get(f"/opds/series/{s_id}").text
        assert "http://vaemendis.net/opds-pse/ns" in xml
        assert "http://vaemendis.net/opds-pse/stream" in xml
        assert 'pse:count="3"' in xml

        # Stream chapter page with width resize
        r_ch_page = client.get(f"/opds/pse/chapter/{ch_id}/page/0?width=200")
        assert r_ch_page.status_code == 200
        assert r_ch_page.headers["content-type"] == "image/jpeg"
        with Image.open(io.BytesIO(r_ch_page.content)) as im:
            assert im.width <= 200

        # Stream CBZ export page
        r_exp_page = client.get(f"/opds/pse/export/{exp_id}/page/0")
        assert r_exp_page.status_code == 200
        assert r_exp_page.headers["content-type"] == "image/jpeg"


def test_cb7_and_cbr_archive_import(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        # Real 7z (.cb7) archive
        img1 = tmp_path / "p01.png"
        img2 = tmp_path / "p02.png"
        img1.write_bytes(_png_bytes(400, 600, (100, 120, 140)))
        img2.write_bytes(_png_bytes(400, 600, (140, 120, 100)))
        cb7_path = tmp_path / "SevenZipManga - Cap 01.cb7"
        with py7zr.SevenZipFile(cb7_path, "w") as sz:
            sz.write(img1, arcname="001.png")
            sz.write(img2, arcname="002.png")

        r7 = client.post("/api/import/local", json={"path": str(cb7_path), "series_title": "SevenZipManga"})
        assert r7.status_code == 200
        assert r7.json()["chapters"][0]["page_count"] == 2

        # Renamed-ZIP .cbr upload
        cbr_buf = io.BytesIO()
        with zipfile.ZipFile(cbr_buf, "w") as zf:
            zf.writestr("001.png", _png_bytes(400, 600, (80, 160, 80)))
            zf.writestr("002.png", _png_bytes(400, 600, (80, 80, 160)))
        rcbr = client.post(
            "/api/import/upload",
            files={"files": ("ClassicHQ - Cap 01.cbr", cbr_buf.getvalue(), "application/octet-stream")},
            data={"series_title": "ClassicHQ"},
        )
        assert rcbr.status_code == 200
        assert rcbr.json()["chapters"][0]["page_count"] == 2


def test_async_plugin_import_cancel_and_global_scheduler(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    # Create a tiny local test plugin returning 2 chapters
    (plugins_dir / "mock_v1_plugin.py").write_text(
        """
import io
from PIL import Image
from komahub.connectors.base import BaseConnector, ConnectorDownloadResult, ConnectorPage, PluginManifest
from komahub.models import ConnectorChapterItem, ConnectorSearchItem

def _img(c):
    b = io.BytesIO()
    Image.new("RGB", (200, 300), c).save(b, format="PNG")
    return b.getvalue()

class MockV1Connector(BaseConnector):
    manifest = PluginManifest(id="mock_v1", name="Mock V1", version="1.0.0", description="Test")

    async def search(self, query: str, page: int = 1):
        return [ConnectorSearchItem(work_id="w1", title="Mock Series")]

    async def list_chapters(self, work_id: str):
        return [
            ConnectorChapterItem(chapter_id="c1", number="1", title="Cap 1"),
            ConnectorChapterItem(chapter_id="c2", number="2", title="Cap 2"),
        ]

    async def fetch_chapter(self, work_id: str, chapter_id: str):
        return ConnectorDownloadResult(pages=[
            ConnectorPage(filename="001.png", data=_img((50, 100, 150))),
            ConnectorPage(filename="002.png", data=_img((150, 100, 50))),
        ])
""",
        encoding="utf-8",
    )

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=plugins_dir)
    app = create_app(settings)
    with TestClient(app) as client:
        # Enqueue async plugin import of chapter 1 only
        r_job = client.post(
            "/api/plugins/import/async",
            json={
                "connector_id": "mock_v1",
                "work_id": "w1",
                "work_title": "Mock Series",
                "chapters": [{"chapter_id": "c1", "number": "1", "title": "Cap 1"}],
            },
        )
        assert r_job.status_code == 202
        job_id = r_job.json()["id"]

        for _ in range(40):
            j = client.get(f"/api/jobs/{job_id}").json()
            if j["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert j["status"] == "completed"

        series_list = client.get("/api/series").json()
        assert len(series_list) == 1
        s_id = series_list[0]["id"]
        assert series_list[0]["chapter_count"] == 1

        # Test Cancel endpoint returns valid JobOut
        rc = client.post(f"/api/jobs/{job_id}/cancel")
        assert rc.status_code == 200

        # Add watch and configure Global Monitor Scheduler with auto_import_new=True
        w = client.post(
            "/api/watches",
            json={
                "series_id": s_id,
                "source_type": "plugin",
                "source_id": "mock_v1",
                "work_id": "w1",
                "work_title": "Mock Series",
            },
        )
        assert w.status_code == 201

        sched = client.put(
            "/api/watches/schedule",
            json={"enabled": False, "interval_hours": 4, "auto_import_new": True},
        )
        assert sched.status_code == 200
        assert sched.json()["config"]["auto_import_new"] is True

        run_now = client.post("/api/watches/schedule/run-now")
        assert run_now.status_code == 200
        data = run_now.json()
        assert data["total_new_chapters"] == 1
        assert len(data["queued_import_jobs"]) == 1

        auto_job_id = data["queued_import_jobs"][0]
        for _ in range(40):
            aj = client.get(f"/api/jobs/{auto_job_id}").json()
            if aj["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert aj["status"] == "completed"
        assert client.get(f"/api/series/{s_id}").json()["chapter_count"] == 2


def test_web_ui_dom_ids_and_version_health(tmp_path: Path):
    web_dir = Path(__file__).resolve().parents[1] / "src" / "komahub" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    js = (web_dir / "app.js").read_text(encoding="utf-8")
    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r'\$\("#([^"]+)"\)', js))
    dynamic_ids = {"reader-panel-canvas"}
    missing = sorted(js_ids - html_ids - dynamic_ids)
    assert not missing, f"Missing DOM IDs in index.html: {missing}"

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        h = client.get("/api/health").json()
        assert h["status"] == "ok"
        assert h["version"] == "1.2.0"
