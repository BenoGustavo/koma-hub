from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from komahub.config import Settings
from komahub.main import create_app
from komahub.services.importer import (
    extract_explicit_series_from_stem,
    infer_chapter_number,
    infer_series_title_from_stem,
    infer_volume_number,
)


def _png_bytes(w: int = 320, h: int = 480, color: tuple[int, int, int] = (80, 120, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_cbz(
    path: Path,
    *,
    n_pages: int = 2,
    comic_info_xml: str | None = None,
    extra_xmls: dict[str, str] | None = None,
    color: tuple[int, int, int] = (70, 110, 150),
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        if comic_info_xml:
            zf.writestr("ComicInfo.xml", comic_info_xml.encode("utf-8"))
        for xname, xbody in (extra_xmls or {}).items():
            zf.writestr(xname, xbody.encode("utf-8"))
        for i in range(1, n_pages + 1):
            zf.writestr(
                f"{i:03d}.png",
                _png_bytes(320, 480, ((color[0] + i * 17) % 255, color[1], color[2])),
            )
    return path


def test_smart_stem_parsing_real_kindle_patterns():
    assert infer_series_title_from_stem("Tokyo Ghoul v01") == "Tokyo Ghoul"
    assert infer_series_title_from_stem("Tokyo Ghoul v.02") == "Tokyo Ghoul"
    assert infer_series_title_from_stem("Tokyo Ghoul:re v14") == "Tokyo Ghoul:re"
    assert infer_series_title_from_stem("Monster - Vol-01") == "Monster"
    assert infer_series_title_from_stem("Monster_Vol_09") == "Monster"
    assert infer_series_title_from_stem("Berserk Tomo 03 [pt-BR]") == "Berserk"
    assert infer_series_title_from_stem("Chainsaw Man #12 (Digital)") == "Chainsaw Man"
    # Title numbers remain protected
    assert infer_series_title_from_stem("Mob Psycho 100 - Cap 03") == "Mob Psycho 100"
    assert infer_series_title_from_stem("20th Century Boys - 12") == "20th Century Boys"
    assert infer_series_title_from_stem("86 - Ch 1") == "86"
    assert infer_series_title_from_stem("Lv999 Villainess Vol. 02") == "Lv999 Villainess"

    # Generic chapter/volume-only stems return None so parent folder name is used
    assert extract_explicit_series_from_stem("Vol 01") is None
    assert extract_explicit_series_from_stem("Vol. 02") is None
    assert extract_explicit_series_from_stem("Cap 03") is None
    assert extract_explicit_series_from_stem("v01") is None
    assert extract_explicit_series_from_stem("01") is None
    assert extract_explicit_series_from_stem("dragon ball") == "Dragon Ball"
    assert extract_explicit_series_from_stem("86 - Ch 1") == "86"

    assert infer_volume_number("Tokyo Ghoul v01") == "01"
    assert infer_volume_number("Tokyo Ghoul v.02") == "02"
    assert infer_volume_number("Monster - Vol-09") == "09"
    assert infer_chapter_number("Tokyo Ghoul v01", series_title="Tokyo Ghoul") == "01"


def test_multiseries_kindle_folder_inspect_import_dedup_nested_and_delete_reimport(tmp_path: Path):
    kindle_mangas = tmp_path / "mangas"
    kindle_mangas.mkdir()

    # 1. KOReader .sdr sidecar directories must be ignored
    sdr_dir = kindle_mangas / "Tokyo Ghoul v01.sdr"
    sdr_dir.mkdir()
    (sdr_dir / "metadata.cbz.lua").write_text("return {}", encoding="utf-8")

    # 2. Tokyo Ghoul with standard ComicInfo.xml
    for v in (1, 2):
        _make_cbz(
            kindle_mangas / f"Tokyo Ghoul v0{v}.cbz",
            n_pages=3,
            color=(180, 40, 60),
            comic_info_xml=(
                "<ComicInfo>"
                f"<Title>Tokyo Ghoul Vol. 0{v}</Title>"
                "<Series>Tokyo Ghoul</Series>"
                f"<Volume>{v}</Volume>"
                f"<Number>{v}</Number>"
                "<Writer>Sui Ishida</Writer>"
                "</ComicInfo>"
            ),
        )

    # 3. Monster without ComicInfo.xml
    for v in (1, 2):
        _make_cbz(
            kindle_mangas / f"Monster - Vol-0{v}.cbz",
            n_pages=4,
            color=(50, 90, 140),
        )

    # 4. Dragon Ball omnibus with multiple chapter-named <ComicInfo> XMLs (no ComicInfo.xml)
    _make_cbz(
        kindle_mangas / "dragon ball.cbz",
        n_pages=5,
        color=(220, 140, 20),
        extra_xmls={
            "Vol.01 Ch.0001 (pt-br)-10.xml": (
                "<ComicInfo><Title>Vol.01 Ch.0001</Title><Series>Dragon Ball</Series></ComicInfo>"
            ),
            "Vol.01 Ch.0002 (pt-br)-12.xml": (
                "<ComicInfo><Title>Vol.01 Ch.0002</Title><Series>Dragon Ball</Series></ComicInfo>"
            ),
        },
    )

    # 5. Nested subfolder containing archives (previously silently ignored!)
    _make_cbz(kindle_mangas / "Berserk" / "Vol 01.cbz", n_pages=2, color=(30, 30, 30))

    # 6. Nested subfolder containing chapter image folders
    naruto_ch1 = kindle_mangas / "Naruto" / "Cap 01"
    naruto_ch1.mkdir(parents=True)
    (naruto_ch1 / "001.png").write_bytes(_png_bytes(320, 480, (240, 130, 30)))
    (naruto_ch1 / "002.png").write_bytes(_png_bytes(320, 480, (240, 160, 50)))

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        # Step A: Fast inspect detects all 5 series cleanly (NEVER creates "mangas")
        insp = client.post("/api/import/local/inspect", json={"path": str(kindle_mangas)})
        assert insp.status_code == 200, insp.text
        idata = insp.json()
        assert idata["kind"] == "multi_series_dir"
        assert idata["total_files"] == 7
        assert idata["new_files"] == 7
        assert idata["duplicate_files"] == 0
        titles = sorted(g["series_title"] for g in idata["series_groups"])
        assert titles == ["Berserk", "Dragon Ball", "Monster", "Naruto", "Tokyo Ghoul"]
        assert "mangas" not in [t.lower() for t in titles]

        # Step B: Selective async import (skip Dragon Ball first via selected_paths)
        selected_paths = [
            item["path"]
            for g in idata["series_groups"]
            if g["series_title"] != "Dragon Ball"
            for item in g["items"]
        ]
        assert len(selected_paths) == 6
        job_res = client.post(
            "/api/import/local/async",
            json={"path": str(kindle_mangas), "selected_paths": selected_paths},
        )
        assert job_res.status_code == 202
        job_id = job_res.json()["id"]

        final = None
        for _ in range(100):
            cur = client.get(f"/api/jobs/{job_id}").json()
            if cur["status"] in ("completed", "failed", "cancelled"):
                final = cur
                break
            time.sleep(0.05)
        assert final is not None and final["status"] == "completed", final
        assert final["result_meta"]["series_count"] == 4
        assert final["result_meta"]["chapters_count"] == 6
        assert final["result_meta"]["skipped_count"] == 0

        series_all = client.get("/api/series").json()
        by_title = {s["title"]: s for s in series_all}
        assert sorted(by_title.keys()) == ["Berserk", "Monster", "Naruto", "Tokyo Ghoul"]
        assert by_title["Tokyo Ghoul"]["author"] == "Sui Ishida"
        assert by_title["Tokyo Ghoul"]["chapter_count"] == 2
        assert by_title["Monster"]["chapter_count"] == 2
        assert by_title["Berserk"]["chapter_count"] == 1
        assert by_title["Naruto"]["chapter_count"] == 1

        # Verify Monster got clean fallback chapter titles & zero-padded volumes
        monster_detail = client.get(f"/api/series/{by_title['Monster']['id']}").json()
        assert [c["volume"] for c in monster_detail["chapters"]] == ["01", "02"]
        assert all(c["title"] for c in monster_detail["chapters"])

        # Step C: Re-inspecting shows 6 duplicates and 1 new (Dragon Ball)
        insp2 = client.post("/api/import/local/inspect", json={"path": str(kindle_mangas)}).json()
        assert insp2["duplicate_files"] == 6
        assert insp2["new_files"] == 1

        # Step D: Importing the whole folder again skips the 6 existing files and imports ONLY Dragon Ball!
        imp2 = client.post("/api/import/local", json={"path": str(kindle_mangas)})
        assert imp2.status_code == 200, imp2.text
        d2 = imp2.json()
        assert d2["skipped_count"] == 6
        assert len(d2["chapters"]) == 1
        assert d2["series"]["title"] == "Dragon Ball"
        assert "Dragon Ball" in d2["chapters"][0]["title"]

        # Step E: Importing a 3rd time creates ZERO duplicates
        imp3 = client.post("/api/import/local", json={"path": str(kindle_mangas)})
        assert imp3.status_code == 200
        assert imp3.json()["skipped_count"] == 7
        assert imp3.json()["chapters"] == []
        assert len(client.get("/api/series").json()) == 5

        # Step F: Deleting Monster clears its dedup hashes so re-importing restores ONLY Monster
        monster_id = by_title["Monster"]["id"]
        assert client.delete(f"/api/series/{monster_id}").status_code == 200
        imp4 = client.post("/api/import/local", json={"path": str(kindle_mangas)})
        assert imp4.status_code == 200
        assert imp4.json()["skipped_count"] == 5
        assert len(imp4.json()["chapters"]) == 2
        assert imp4.json()["series"]["title"] == "Monster"


def test_multifile_upload_keeps_distinct_series_separate(tmp_path: Path):
    cbz_a = _make_cbz(tmp_path / "Monster - Vol-01.cbz", n_pages=2, color=(40, 80, 120))
    cbz_b = _make_cbz(
        tmp_path / "Tokyo Ghoul v01.cbz",
        n_pages=2,
        color=(180, 40, 40),
        comic_info_xml="<ComicInfo><Series>Tokyo Ghoul</Series><Title>Tokyo Ghoul Vol. 01</Title><Volume>1</Volume><Number>1</Number></ComicInfo>",
    )

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        res = client.post(
            "/api/import/upload",
            files=[
                ("files", (cbz_a.name, cbz_a.read_bytes(), "application/octet-stream")),
                ("files", (cbz_b.name, cbz_b.read_bytes(), "application/octet-stream")),
            ],
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["series_count"] == 2
        titles = sorted(s["title"] for s in client.get("/api/series").json())
        assert titles == ["Monster", "Tokyo Ghoul"]


def test_tankobon_volume_import_marks_volumes_complete(tmp_path: Path):
    # A full volume (>= 80 pages) imported with explicit volume should auto-set chapters_per_volume=1
    vol1 = _make_cbz(tmp_path / "Monster - Vol-01.cbz", n_pages=85, color=(50, 50, 50))
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        res = client.post("/api/import/local", json={"path": str(vol1)})
        assert res.status_code == 200
        sid = res.json()["series"]["id"]
        vdata = client.get(f"/api/series/{sid}/volumes").json()
        assert vdata["chapters_per_volume"] == 1
        assert len(vdata["volumes"]) == 1
        assert vdata["volumes"][0]["is_complete"] is True
        assert vdata["volumes"][0]["missing_to_close"] == 0


def test_local_import_cancellation_leaves_no_partial_chapters(tmp_path: Path):
    from komahub.db import Database
    from komahub.services.importer import ImportCancelledError, import_local_path

    cbz = _make_cbz(tmp_path / "CancelManga - Vol-01.cbz", n_pages=20, color=(90, 90, 90))
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    db = Database(cfg.db_path)

    calls = {"n": 0}

    def cancel_after_few_pages() -> bool:
        calls["n"] += 1
        return calls["n"] >= 6

    try:
        import_local_path(cfg, db, str(cbz), cancel_cb=cancel_after_few_pages)
        assert False, "Expected ImportCancelledError"
    except ImportCancelledError:
        pass

    # No orphan empty series, no corrupt/partial chapter in DB, and no leftover files on disk
    assert db.list_series() == []
    if cfg.library_dir.exists():
        for ser_dir in cfg.library_dir.iterdir():
            assert list(ser_dir.iterdir()) == []

