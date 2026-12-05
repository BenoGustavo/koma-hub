from __future__ import annotations

import hashlib
import shutil
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from komahub.config import Settings
from komahub.main import create_app
from komahub.services.imaging import (
    apply_auto_levels,
    apply_eink_enhancement,
    is_blank_page,
    is_color_page,
    resize_fit,
)
from komahub.services.importer import infer_chapter_number, infer_series_title_from_stem
from komahub.services.panels import detect_panels_from_image

REPO_PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def _make_bw_art(path: Path, size=(800, 1100), ink=(40, 40, 40), paper=(220, 220, 220)) -> Path:
    img = Image.new("RGB", size, paper)
    draw = ImageDraw.Draw(img)
    w, h = size
    for y in range(100, h - 100, 40):
        draw.line([80, y, w - 80, y + 15], fill=ink, width=6)
    draw.rectangle([90, 90, w - 90, h - 90], outline=ink, width=8)
    img.save(path, format="PNG")
    return path


def _make_color_cover(path: Path, size=(800, 1100)) -> Path:
    img = Image.new("RGB", size, (250, 240, 225))
    draw = ImageDraw.Draw(img)
    draw.rectangle([60, 60, 740, 500], fill=(240, 95, 25))
    draw.ellipse([180, 520, 620, 960], fill=(35, 130, 230))
    img.save(path, format="PNG")
    return path


def _make_4panel_manga_page(path: Path) -> Path:
    """Create a 800x1200 manga page with 4 clearly separated panels (2x2) and white gutters."""
    img = Image.new("RGB", (800, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Top-left, Top-right, Bottom-left, Bottom-right with wide 40px white gutters
    panels = [
        (40, 40, 370, 560, (120, 120, 120)),
        (430, 40, 760, 560, (80, 80, 80)),
        (40, 630, 370, 1150, (150, 150, 150)),
        (430, 630, 760, 1150, (50, 50, 50)),
    ]
    for x0, y0, x1, y1, col in panels:
        draw.rectangle([x0, y0, x1, y1], fill=col, outline=(0, 0, 0), width=6)
    img.save(path, format="PNG")
    return path


def test_smart_color_auto_levels_anti_moire_blank_and_smart_title_parser(tmp_path: Path):
    # Smart Color Preservation
    cover_p = _make_color_cover(tmp_path / "cover.png")
    bw_p = _make_bw_art(tmp_path / "bw.png")
    blank_img = Image.new("RGB", (600, 900), (254, 254, 254))

    with Image.open(cover_p) as c_img, Image.open(bw_p) as b_img:
        assert is_color_page(c_img) is True
        assert is_color_page(b_img) is False
        assert is_blank_page(blank_img) is True
        assert is_blank_page(b_img) is False

        out_cover, kept_c = apply_eink_enhancement(c_img, grayscale=True, preserve_color_pages=True)
        out_bw, kept_bw = apply_eink_enhancement(b_img, grayscale=True, preserve_color_pages=True, auto_levels=True)
        assert kept_c is True and out_cover.mode == "RGB"
        assert kept_bw is False and out_bw.mode == "L"

        # Auto-levels stretches washed-out (40..220) to true black (0) and pure white (255)
        leveled = apply_auto_levels(b_img.convert("L"))
        lo, hi = leveled.getextrema()
        assert lo == 0 and hi == 255

        # Anti-Moiré downscale preserves crisp size without errors
        down = resize_fit(b_img, 400, 600, anti_moire=True)
        assert down.width <= 400 and down.height <= 600

    # Smart title parser protects numbers belonging to series titles
    assert infer_series_title_from_stem("Mob Psycho 100 - Cap 03") == "Mob Psycho 100"
    assert infer_chapter_number("Mob Psycho 100 - Cap 03", series_title="Mob Psycho 100") == "03"
    assert infer_series_title_from_stem("20th Century Boys - 12") == "20th Century Boys"
    assert infer_chapter_number("20th Century Boys - 12", series_title="20th Century Boys") == "12"
    assert infer_series_title_from_stem("86 - Ch 1") == "86"
    assert infer_chapter_number("86 - Ch 1", series_title="86") == "1"
    assert infer_series_title_from_stem("Lv999 Villainess Vol. 02") == "Lv999 Villainess"
    assert infer_chapter_number("Lv999 Villainess Vol. 02", series_title="Lv999 Villainess") == "02"


def test_guided_panel_detector_rtl_order(tmp_path: Path):
    p = _make_4panel_manga_page(tmp_path / "four_panels.png")
    with Image.open(p) as img:
        rtl_boxes = detect_panels_from_image(img, direction="rtl")
        ltr_boxes = detect_panels_from_image(img, direction="ltr")

    assert len(rtl_boxes) == 4
    # In Manga RTL: panel 0 is top-right (x > 0.45, y < 0.3), panel 1 is top-left (x < 0.2, y < 0.3),
    # panel 2 is bottom-right (x > 0.45, y > 0.45), panel 3 is bottom-left (x < 0.2, y > 0.45)
    assert rtl_boxes[0].x > 0.45 and rtl_boxes[0].y < 0.2
    assert rtl_boxes[1].x < 0.20 and rtl_boxes[1].y < 0.2
    assert rtl_boxes[2].x > 0.45 and rtl_boxes[2].y > 0.45
    assert rtl_boxes[3].x < 0.20 and rtl_boxes[3].y > 0.45

    # In LTR: panel 0 is top-left!
    assert ltr_boxes[0].x < 0.20 and ltr_boxes[0].y < 0.2


def test_kepub_autosplit_pdf_import_dynamic_opds_profile_editor_panel_api_and_monitor(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    shutil.copy2(REPO_PLUGINS / "example_local_folder.py", plugins_dir / "example_local_folder.py")

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=plugins_dir)
    app = create_app(settings)
    client = TestClient(app)

    # 1. Native PDF Import (create a real 3-page PDF using Pillow)
    pdf_path = tmp_path / "Mob Psycho 100 - Cap 01.pdf"
    p1 = Image.new("RGB", (600, 900), (240, 110, 30))
    p2 = Image.new("RGB", (600, 900), (235, 235, 235))
    ImageDraw.Draw(p2).rectangle([60, 60, 540, 840], outline=(20, 20, 20), width=8)
    p3 = Image.new("RGB", (600, 900), (255, 255, 255))  # blank page
    p1.save(pdf_path, format="PDF", save_all=True, append_images=[p2, p3])

    imp_pdf = client.post("/api/import/local", json={"path": str(pdf_path)})
    assert imp_pdf.status_code == 200
    series = imp_pdf.json()["series"]
    ch1 = imp_pdf.json()["chapters"][0]
    assert series["title"] == "Mob Psycho 100"
    assert ch1["number"] == "01"
    assert ch1["page_count"] == 3

    # Add Chapter 2 with a 4-panel manga page + color cover + blank page
    ch2_dir = tmp_path / "Cap 02"
    ch2_dir.mkdir()
    _make_color_cover(ch2_dir / "001.png")
    _make_4panel_manga_page(ch2_dir / "002.png")
    Image.new("RGB", (600, 900), (255, 255, 255)).save(ch2_dir / "003.png")
    imp_ch2 = client.post(
        "/api/import/local",
        json={"path": str(ch2_dir), "series_id": series["id"], "chapter_number": "2"},
    )
    assert imp_ch2.status_code == 200
    ch2 = imp_ch2.json()["chapters"][0]

    # 2. Export Native Kobo .kepub.epub with Smart Color + Blank Page Removal
    kepub_res = client.post(
        "/api/convert",
        json={
            "series_id": series["id"],
            "chapter_ids": [ch1["id"], ch2["id"]],
            "output_format": "kepub",
            "preset_id": "kobo_colour",
            "remove_blank_pages": True,
            "volume": "01",
        },
    )
    assert kepub_res.status_code == 201
    kepub_exp = kepub_res.json()
    assert kepub_exp["file_name"].endswith(".kepub.epub")
    # 6 raw pages minus 2 blank pages = 4 pages!
    assert kepub_exp["page_count"] == 4
    with zipfile.ZipFile(settings.exports_dir / f"series_{series['id']}" / kepub_exp["file_name"], "r") as zf:
        assert zf.infolist()[0].filename == "mimetype"
        p1_xhtml = zf.read("OEBPS/pages/page_0001.xhtml").decode("utf-8")
        assert 'class="koboSpan"' in p1_xhtml
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'name="book-type" content="comic"' in opf

    # 3. Auto-Split by max_size_mb (force split with tiny 0.015 MB threshold)
    split_res = client.post(
        "/api/convert",
        json={
            "series_id": series["id"],
            "chapter_ids": [ch1["id"], ch2["id"]],
            "output_format": "cbz",
            "preset_id": "original",
            "max_size_mb": 0.015,
        },
    )
    assert split_res.status_code == 201
    assert len(split_res.json()["part_export_ids"]) >= 2
    assert "Parte 1 de" in split_res.json()["title"]

    # 4. Panel-Split Export for 6-inch screens + Guided Panel API
    panels_api = client.get(f"/api/chapters/{ch2['id']}/pages/1/panels?direction=rtl")
    assert panels_api.status_code == 200
    assert len(panels_api.json()["panels"]) == 4

    psplit = client.post(
        "/api/convert",
        json={
            "series_id": series["id"],
            "chapter_ids": [ch2["id"]],
            "output_format": "cbz",
            "preset_id": "koreader",
            "panel_split": True,
            "remove_blank_pages": True,
        },
    )
    assert psplit.status_code == 201
    assert psplit.json()["page_count"] >= 5  # 1 cover + 4 detected panels

    # 5. Dynamic On-the-Fly OPDS by Device Preset + Disk Cache
    assert client.get("/opds/presets").status_code == 200
    assert client.get("/opds/preset/kobo_colour").status_code == 200
    assert client.get(f"/opds/preset/kobo_colour/series/{series['id']}").status_code == 200

    dyn_dl = client.get(f"/opds/preset/kobo_colour/download/chapter/{ch2['id']}")
    assert dyn_dl.status_code == 200
    assert dyn_dl.headers["content-type"] == "application/epub+zip"
    assert (settings.opds_cache_dir / "kobo_colour" / f"ch_{ch2['id']}.kepub.epub").exists()

    # 6. 1-Click KOReader Manga Profile Lua Generator
    lua_res = client.get("/api/koreader/profile.lua")
    assert lua_res.status_code == 200
    assert "kopt_page_direction" in lua_res.text
    assert "KomaHub Manga RTL" in lua_res.text

    # 7. Dashboard Summary uniting Web Progress + KOReader kosync + Savings
    client.put(
        "/api/progress",
        json={"series_id": series["id"], "chapter_id": ch1["id"], "page_index": 1, "total_pages": 3, "mode": "panel_rtl"},
    )
    pw_md5 = hashlib.md5(b"1234").hexdigest()
    client.post("/kosync/users/create", json={"username": "reader", "password": pw_md5})
    client.put(
        "/kosync/syncs/progress",
        headers={"x-auth-user": "reader", "x-auth-key": pw_md5},
        json={"document": kepub_exp["kosync_hash"], "progress": "2", "percentage": 0.5, "device": "Kobo"},
    )
    dash = client.get("/api/dashboard").json()
    assert dash["total_series"] == 1
    assert len(dash["continue_reading"]) == 2
    assert {x["source"] for x in dash["continue_reading"]} == {"web", "koreader"}

    # 8. Visual Chapter Page Editor (Inspect, Rotate, Reorder, Delete Blank)
    insp = client.get(f"/api/chapters/{ch2['id']}/pages/inspect").json()
    assert insp["count"] == 3
    assert insp["blank_count"] == 1
    assert insp["pages"][0]["is_color"] is True
    assert insp["pages"][2]["is_blank"] is True

    rot = client.post(f"/api/chapters/{ch2['id']}/pages/0/rotate", json={"degrees": 90})
    assert rot.status_code == 200
    assert rot.json()["width"] == 1100 and rot.json()["height"] == 800

    reord = client.post(f"/api/chapters/{ch2['id']}/pages/reorder", json={"order": [1, 0, 2]})
    assert reord.status_code == 200

    del_pg = client.post(f"/api/chapters/{ch2['id']}/pages/delete", json={"indices": [2]})
    assert del_pg.status_code == 200
    assert del_pg.json()["page_count"] == 2

    # 9. Series Update Monitor ("Arr-lite") with LocalInboxPlugin
    inbox_work = settings.data_dir / "inbox" / "Monitored Manga"
    (inbox_work / "Cap 01").mkdir(parents=True)
    _make_bw_art(inbox_work / "Cap 01" / "001.png")

    # Import Ch 1 via plugin
    chs = client.get("/api/plugins/local_inbox_example/chapters", params={"work_id": "Monitored Manga"}).json()
    imp_p = client.post(
        "/api/plugins/import",
        json={
            "connector_id": "local_inbox_example",
            "work_id": "Monitored Manga",
            "work_title": "Monitored Manga",
            "chapters": chs,
        },
    ).json()
    mon_series_id = imp_p["series"]["id"]

    # Register monitor & check -> 0 new chapters initially
    watch = client.post(
        "/api/watches",
        json={
            "series_id": mon_series_id,
            "source_type": "plugin",
            "source_id": "local_inbox_example",
            "work_id": "Monitored Manga",
            "work_title": "Monitored Manga",
        },
    ).json()
    chk1 = client.post(f"/api/watches/{watch['id']}/check").json()
    assert chk1["new_chapters_count"] == 0

    # New chapter arrives in decoupled source!
    (inbox_work / "Cap 02").mkdir(parents=True)
    _make_bw_art(inbox_work / "Cap 02" / "001.png")

    chk_all = client.post("/api/watches/check-all").json()
    assert chk_all["total_new_chapters"] == 1
    assert chk_all["watches"][0]["new_chapters"][0]["number"] == "02"
