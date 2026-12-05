from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from komahub.config import Settings
from komahub.main import create_app


def _png_bytes(w: int = 400, h: int = 600, color: tuple[int, int, int] = (70, 110, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _create_cbz(path: Path, pages: int = 2) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(1, pages + 1):
            zf.writestr(f"{i:03d}.png", _png_bytes(400, 600, (40 * i, 90, 130)))
    return path


def test_volume_builder_covers_auto_embed_and_chapter_edit(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        sid = None
        cids = []
        for i in range(1, 6):
            cbz = _create_cbz(tmp_path / f"Ronin - Cap {i:02d}.cbz", pages=2)
            r = client.post(
                "/api/import/local",
                json={"path": str(cbz), "series_id": sid, "series_title": "Ronin", "chapter_number": str(i)},
            )
            assert r.status_code == 200
            sid = r.json()["series"]["id"]
            cids.append(r.json()["chapters"][0]["id"])

        # Initially 5 unassigned chapters
        v0 = client.get(f"/api/series/{sid}/volumes").json()
        assert v0["unassigned_count"] == 5
        assert v0["volumes"] == []

        # Auto-assign 3 chapters per volume -> Vol 01 (complete 3/3), Vol 02 (incomplete 2/3, missing 1)
        v1 = client.post(
            f"/api/series/{sid}/volumes/auto-assign",
            json={"chapters_per_volume": 3, "start_volume": 1, "overwrite_existing": True},
        )
        assert v1.status_code == 200
        data = v1.json()
        assert data["unassigned_count"] == 0
        assert len(data["volumes"]) == 2
        vol1, vol2 = data["volumes"]
        assert vol1["volume"] == "01"
        assert vol1["is_complete"] is True
        assert vol1["missing_to_close"] == 0
        assert vol2["volume"] == "02"
        assert vol2["is_complete"] is False
        assert vol2["missing_to_close"] == 1

        # Upload custom cover for Vol 01
        up = client.post(
            f"/api/series/{sid}/volumes/01/cover/upload",
            files={"file": ("vol01.png", _png_bytes(500, 750, (220, 40, 40)), "image/png")},
        )
        assert up.status_code == 200
        assert client.get(f"/api/series/{sid}/volumes/01/cover").status_code == 200

        # Set Vol 02 cover from chapter page
        fp = client.post(
            f"/api/series/{sid}/volumes/02/cover/from-page",
            json={"chapter_id": cids[3], "page_index": 0},
        )
        assert fp.status_code == 200
        assert client.get(f"/api/series/{sid}/volumes/02/cover").status_code == 200

        # Export ONLY complete volumes -> should queue 1 job (Vol 01 only)
        exp_all = client.post(
            f"/api/series/{sid}/volumes/export-all",
            json={"output_format": "cbz", "preset_id": "koreader", "only_complete": True},
        )
        assert exp_all.status_code == 202
        assert exp_all.json()["enqueued_count"] == 1
        job_id = exp_all.json()["jobs"][0]["id"]

        for _ in range(50):
            j = client.get(f"/api/jobs/{job_id}").json()
            if j["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert j["status"] == "completed"
        export_id = j["result_export_ids"][0]

        # Vol 01 has 3 chapters * 2 pages = 6 pages + 1 embedded custom volume cover = 7 pages!
        exp_row = next(e for e in client.get(f"/api/exports?series_id={sid}").json() if e["id"] == export_id)
        assert exp_row["page_count"] == 7

        # Edit chapter 5 to move it to Vol 03 and set custom title
        ed = client.patch(f"/api/chapters/{cids[4]}", json={"number": "5", "title": "Arco Final", "volume": "03"})
        assert ed.status_code == 200
        assert ed.json()["volume"] == "03"
        assert ed.json()["title"] == "Arco Final"
        v2 = client.get(f"/api/series/{sid}/volumes").json()
        assert [v["volume"] for v in v2["volumes"]] == ["01", "02", "03"]


def test_favorites_bookmarks_and_bulk_series_actions(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        cbz1 = _create_cbz(tmp_path / "Obra A - Cap 01.cbz", pages=3)
        cbz2 = _create_cbz(tmp_path / "Obra B - Cap 01.cbz", pages=3)
        r1 = client.post("/api/import/local", json={"path": str(cbz1), "series_title": "Obra A"})
        r2 = client.post("/api/import/local", json={"path": str(cbz2), "series_title": "Obra B"})
        s1, c1 = r1.json()["series"]["id"], r1.json()["chapters"][0]["id"]
        s2 = r2.json()["series"]["id"]

        p2_id = client.post("/api/profiles", json={"name": "Perfil 2"}).json()["id"]
        h1 = {"X-KomaHub-Profile": "1"}
        h2 = {"X-KomaHub-Profile": str(p2_id)}

        # Favorite isolated per profile
        assert client.post(f"/api/series/{s1}/favorite", json={"favorite": True}, headers=h1).status_code == 200
        assert [s["id"] for s in client.get("/api/series?favorite_only=true", headers=h1).json()] == [s1]
        assert client.get("/api/series?favorite_only=true", headers=h2).json() == []

        # Bookmarks isolated per profile
        bm = client.post(
            "/api/bookmarks",
            json={"series_id": s1, "chapter_id": c1, "page_index": 2, "note": "Cena épica"},
            headers=h1,
        )
        assert bm.status_code == 201
        bm_id = bm.json()["id"]
        assert len(client.get("/api/bookmarks", headers=h1).json()) == 1
        assert len(client.get("/api/bookmarks", headers=h2).json()) == 0
        assert client.delete(f"/api/bookmarks/{bm_id}", headers=h1).status_code == 200
        assert client.get("/api/bookmarks", headers=h1).json() == []

        # Bulk actions: mark both read, move to lib 2, then delete s2
        lib2 = client.post("/api/libraries", json={"name": "HQs"}).json()["id"]
        b1 = client.post("/api/series/bulk", json={"series_ids": [s1, s2], "action": "mark_read"}, headers=h1)
        assert b1.status_code == 200 and b1.json()["affected"] == 2
        assert all(s["read_status"] == "completed" for s in client.get("/api/series", headers=h1).json())

        b2 = client.post(
            "/api/series/bulk",
            json={"series_ids": [s2], "action": "set_library", "library_id": lib2},
            headers=h1,
        )
        assert b2.status_code == 200
        assert client.get(f"/api/series/{s2}").json()["library_id"] == lib2

        b3 = client.post("/api/series/bulk", json={"series_ids": [s2], "action": "delete"}, headers=h1)
        assert b3.status_code == 200
        assert [s["id"] for s in client.get("/api/series").json()] == [s1]
