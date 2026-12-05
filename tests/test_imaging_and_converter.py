from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw

from komahub.config import Settings
from komahub.db import Database
from komahub.models import ConvertRequest, DevicePresetId, ImageEncoding, OutputFormat, ReadingDirection, SpreadMode
from komahub.services.converter import convert_and_export
from komahub.services.imaging import auto_crop_margins, handle_spread
from komahub.services.importer import import_local_path


def _make_sample_page(path: Path, width: int = 1000, height: int = 1400, border: int = 120, color=(20, 40, 200)) -> Path:
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([border, border, width - border, height - border], fill=color, outline=(0, 0, 0), width=6)
    img.save(path, format="PNG")
    return path


def _make_spread_page(path: Path) -> Path:
    # Wide spread: left half red, right half blue
    img = Image.new("RGB", (2000, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 980, 1180], fill=(220, 30, 30))
    draw.rectangle([1020, 20, 1980, 1180], fill=(30, 30, 220))
    img.save(path, format="PNG")
    return path


def test_auto_crop_removes_white_margins(tmp_path: Path):
    p = _make_sample_page(tmp_path / "bordered.png", width=1000, height=1400, border=150)
    with Image.open(p) as img:
        cropped = auto_crop_margins(img, threshold=245, pad=5)
    assert cropped.width < 750
    assert cropped.height < 1150


def test_spread_split_rtl_and_ltr(tmp_path: Path):
    p = _make_spread_page(tmp_path / "spread.png")
    with Image.open(p) as img:
        rtl_pages = handle_spread(img, SpreadMode.SPLIT_RTL)
        ltr_pages = handle_spread(img, SpreadMode.SPLIT_LTR)
        rotated = handle_spread(img, SpreadMode.ROTATE)

    assert len(rtl_pages) == 2
    # RTL puts right half (blue) first, left half (red) second
    r0 = rtl_pages[0].getpixel((500, 600))
    r1 = rtl_pages[1].getpixel((500, 600))
    assert r0[2] > r0[0]  # blue
    assert r1[0] > r1[2]  # red

    l0 = ltr_pages[0].getpixel((500, 600))
    assert l0[0] > l0[2]  # red first in LTR

    assert len(rotated) == 1
    assert rotated[0].height > rotated[0].width


def test_volume_merge_cbz_epub_pdf_and_images_zip(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    settings.ensure_directories()
    db = Database(settings.db_path)

    # Create a local series directory with 2 chapter folders (including a double-page spread)
    src_series = tmp_path / "Orange_Raw"
    ch1_dir = src_series / "Cap 01"
    ch2_dir = src_series / "Cap 02"
    ch1_dir.mkdir(parents=True)
    ch2_dir.mkdir(parents=True)

    _make_sample_page(ch1_dir / "1.png")
    _make_sample_page(ch1_dir / "2.png")
    _make_sample_page(ch2_dir / "1.png")
    _make_spread_page(ch2_dir / "2.png")

    imported = import_local_path(settings, db, str(src_series), series_title="Orange")
    series = imported["series"]
    chapters = imported["chapters"]
    assert series["title"] == "Orange"
    assert len(chapters) == 2
    chapter_ids = [c["id"] for c in chapters]

    # 1. Merge into Volume 01 CBZ with KOReader preset + spread split RTL
    cbz_exp = convert_and_export(
        settings,
        db,
        ConvertRequest(
            series_id=series["id"],
            chapter_ids=chapter_ids,
            output_format=OutputFormat.CBZ,
            preset_id=DevicePresetId.KOREADER,
            volume="01",
            spread_mode=SpreadMode.SPLIT_RTL,
            image_encoding=ImageEncoding.PNG,
        ),
    )
    assert cbz_exp["page_count"] == 5  # 2 + 1 + 2 (split spread)
    cbz_path = Path(cbz_exp["file_path"])
    assert cbz_path.exists()
    with zipfile.ZipFile(cbz_path, "r") as zf:
        names = zf.namelist()
        assert "0001.png" in names
        assert "0005.png" in names
        assert "ComicInfo.xml" in names
        root = ET.fromstring(zf.read("ComicInfo.xml"))
        assert root.findtext("Series") == "Orange"
        assert root.findtext("Volume") == "01"
        assert root.findtext("Manga") == "YesAndRightToLeft"
        bookmarks = [p.attrib.get("Bookmark") for p in root.findall("./Pages/Page") if p.attrib.get("Bookmark")]
        assert len(bookmarks) == 2

    # 2. Export EPUB 3 Fixed-Layout RTL (Kindle preset)
    epub_exp = convert_and_export(
        settings,
        db,
        ConvertRequest(
            series_id=series["id"],
            chapter_ids=chapter_ids,
            output_format=OutputFormat.EPUB,
            preset_id=DevicePresetId.KINDLE_PW,
            volume="01",
            reading_direction=ReadingDirection.RTL,
        ),
    )
    epub_path = Path(epub_exp["file_path"])
    assert epub_path.exists()
    with zipfile.ZipFile(epub_path, "r") as zf:
        infos = zf.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'page-progression-direction="rtl"' in opf
        assert "pre-paginated" in opf
        nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
        assert "Cap. 01" in nav or "Cap. 1" in nav

    # 3. Export PDF
    pdf_exp = convert_and_export(
        settings,
        db,
        ConvertRequest(
            series_id=series["id"],
            chapter_ids=chapter_ids,
            output_format=OutputFormat.PDF,
            preset_id=DevicePresetId.TABLET,
        ),
    )
    pdf_bytes = Path(pdf_exp["file_path"]).read_bytes()
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 1000

    # 4. Export Images ZIP
    zip_exp = convert_and_export(
        settings,
        db,
        ConvertRequest(
            series_id=series["id"],
            chapter_ids=[chapter_ids[0]],
            output_format=OutputFormat.IMAGES_ZIP,
            preset_id=DevicePresetId.ORIGINAL,
        ),
    )
    with zipfile.ZipFile(zip_exp["file_path"], "r") as zf:
        assert zf.namelist() == ["0001.png", "0002.png"]
