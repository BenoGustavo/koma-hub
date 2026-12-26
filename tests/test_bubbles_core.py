from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from komahub.config import Settings
from komahub.services.bubbles_core import (
    EMBEDDED_FILENAME,
    ENGINE_NAME,
    SCHEMA_VERSION,
    filter_and_deduplicate_detections,
    load_bubble_map,
    make_empty_bubble_map,
    merge_scan_pages,
    reorder_page_bubbles,
    save_bubble_map_atomic,
    sidecar_path_for_cbz,
    validate_bubble_map,
)
from komahub.services.cbz_loader import (
    MUPDF_CBZ_EXTENSIONS,
    list_cbz_image_entries,
    open_cbz_page_image,
    read_embedded_bubbles_json,
    write_embedded_bubbles_json_atomic,
)


def _img_bytes(w: int, h: int, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (255, 255, 255)).save(buf, format=fmt)
    return buf.getvalue()


def test_cbz_loader_webp_natural_sort_and_special_names(tmp_path: Path):
    cbz = tmp_path / "Capítulo 01 $test (PT-BR).cbz"
    with zipfile.ZipFile(cbz, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("ComicInfo.xml", "<ComicInfo/>")
        zf.writestr(EMBEDDED_FILENAME, "{}")
        zf.writestr("Ch01/page_10.webp", _img_bytes(20, 30, "WEBP"))
        zf.writestr("ch01/page_2.jpg", _img_bytes(20, 30, "JPEG"))
        zf.writestr("001_001.png", _img_bytes(20, 30, "PNG"))
        zf.writestr("001-002.webp", _img_bytes(20, 30, "WEBP"))
        zf.writestr("Ch01/page_1.png", _img_bytes(20, 30, "PNG"))
    entries = list_cbz_image_entries(cbz)
    assert entries == [
        "001-002.webp",
        "001_001.png",
        "Ch01/page_1.png",
        "ch01/page_2.jpg",
        "Ch01/page_10.webp",
    ]


def test_embedded_json_atomic_roundtrip_preserves_images(tmp_path: Path):
    cbz = tmp_path / "vol.cbz"
    with zipfile.ZipFile(cbz, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("0001.webp", _img_bytes(30, 40, "WEBP"))
        zf.writestr("ComicInfo.xml", "<ComicInfo/>")
    payload = make_empty_bubble_map(source_pages=1, direction="rtl")
    payload["pages"]["1"] = {"w": 30, "h": 40, "spread": False, "edited": True, "bubbles": []}
    write_embedded_bubbles_json_atomic(cbz, payload)
    loaded = read_embedded_bubbles_json(cbz)
    assert loaded is not None
    assert loaded["schema_version"] == SCHEMA_VERSION
    assert list_cbz_image_entries(cbz) == ["0001.webp"]
    with zipfile.ZipFile(cbz, "r") as zf:
        assert "ComicInfo.xml" in zf.namelist()


def test_corrupt_or_mismatched_bubble_map_degrades_gracefully(tmp_path: Path):
    bad = tmp_path / "broken.bubbles.json"
    bad.write_text("{truncated json", encoding="utf-8")
    assert load_bubble_map(bad) is None
    assert validate_bubble_map({"schema_version": 99, "pages": {}}) is None
    stale = make_empty_bubble_map(source_pages=10)
    assert validate_bubble_map(stale, expected_pages=12) is None
    assert validate_bubble_map(stale, expected_pages=10) is not None


def test_filter_dedup_clamps_coords_and_merges_text_inside_bubble():
    raw = [
        {"x": 0.1, "y": 0.1, "w": 0.25, "h": 0.2, "kind": "bubble", "conf": 0.92},
        {"x": 0.13, "y": 0.13, "w": 0.18, "h": 0.14, "kind": "text_bubble", "conf": 0.88},  # inside bubble
        {"x": 0.92, "y": 0.01, "w": 0.10, "h": 0.12, "kind": "text_bubble", "conf": 0.60},  # orphan near edge
        {"x": 0.40, "y": 0.40, "w": 0.05, "h": 0.02, "kind": "text_free", "conf": 0.70},    # excluded when False
        {"x": 0.105, "y": 0.105, "w": 0.24, "h": 0.19, "kind": "bubble", "conf": 0.75},     # duplicate NMS
    ]
    out = filter_and_deduplicate_detections(raw, conf_threshold=0.35, include_free_text=False)
    assert len(out) == 2
    for b in out:
        assert 0.0 <= b["x"] <= 1.0 and 0.0 <= b["y"] <= 1.0
        assert b["x"] + b["w"] <= 1.0001 and b["y"] + b["h"] <= 1.0001
        assert b["w"] > 0 and b["h"] > 0


def test_reorder_page_bubbles_rtl_panels_and_double_spread():
    # Double-page spread (w/h >= 1.25): right half must come before left half in RTL
    bubbles = [
        {"x": 0.10, "y": 0.10, "w": 0.10, "h": 0.10, "kind": "bubble", "conf": 0.9},  # left page top-left
        {"x": 0.35, "y": 0.10, "w": 0.10, "h": 0.10, "kind": "bubble", "conf": 0.9},  # left page top-right
        {"x": 0.60, "y": 0.10, "w": 0.10, "h": 0.10, "kind": "bubble", "conf": 0.9},  # right page top-left
        {"x": 0.85, "y": 0.10, "w": 0.10, "h": 0.10, "kind": "bubble", "conf": 0.9},  # right page top-right
    ]
    panels = [
        (0.02, 0.02, 0.46, 0.96),
        (0.52, 0.02, 0.46, 0.96),
    ]
    ordered_rtl = reorder_page_bubbles(bubbles, panels, page_w=2000, page_h=1400, direction="rtl")
    assert [b["x"] for b in ordered_rtl] == [0.85, 0.60, 0.35, 0.10]
    ordered_ltr = reorder_page_bubbles(bubbles, panels, page_w=2000, page_h=1400, direction="ltr")
    assert [b["x"] for b in ordered_ltr] == [0.10, 0.35, 0.60, 0.85]


def test_merge_scan_pages_preserves_edited_unless_force(tmp_path: Path):
    existing = make_empty_bubble_map(source_pages=2)
    existing["pages"]["1"] = {"w": 100, "h": 140, "spread": False, "edited": True, "bubbles": [{"x": 0.5, "y": 0.5, "w": 0.1, "h": 0.1, "kind": "manual", "conf": 1.0}]}
    existing["pages"]["2"] = {"w": 100, "h": 140, "spread": False, "edited": False, "bubbles": []}
    fresh = {
        "1": {"w": 100, "h": 140, "spread": False, "edited": False, "bubbles": []},
        "2": {"w": 100, "h": 140, "spread": False, "edited": False, "bubbles": [{"x": 0.2, "y": 0.2, "w": 0.1, "h": 0.1, "kind": "bubble", "conf": 0.8}]},
    }
    kept = merge_scan_pages(existing, fresh, source_pages=2, direction="rtl", scan_mode="rescan_unedited")
    assert kept["manually_edited"] is True
    assert len(kept["pages"]["1"]["bubbles"]) == 1
    assert len(kept["pages"]["2"]["bubbles"]) == 1

    forced = merge_scan_pages(existing, fresh, source_pages=2, direction="rtl", scan_mode="force")
    assert forced["manually_edited"] is False
    assert forced["pages"]["1"]["bubbles"] == []

    p = sidecar_path_for_cbz(tmp_path / "Tokyo Ghoul v10.cbz")
    assert p.name == "Tokyo Ghoul v10.bubbles.json"
    save_bubble_map_atomic(p, kept)
    assert load_bubble_map(p, expected_pages=2) is not None
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    assert cfg.models_dir == (tmp_path / "data" / "models" / "bubbles").resolve()


def test_cbz_loader_extensions_bom_subfolder_encrypted_and_errors(tmp_path: Path):
    assert len(MUPDF_CBZ_EXTENSIONS) == 21
    assert ".webp" in MUPDF_CBZ_EXTENSIONS
    assert ".jbig2" in MUPDF_CBZ_EXTENSIONS

    # Corrupt archive raises ValueError for list_cbz_image_entries and returns None for embedded read
    bad_cbz = tmp_path / "bad.cbz"
    bad_cbz.write_bytes(b"not a zip file")
    with pytest.raises(ValueError):
        list_cbz_image_entries(bad_cbz)
    assert read_embedded_bubbles_json(bad_cbz) is None

    # Subfolder UTF-8 BOM komabubbles.json + __MACOSX decoy + corrupt image + valid image
    cbz = tmp_path / "bom.cbz"
    payload = make_empty_bubble_map(source_pages=1, direction="rtl", engine=ENGINE_NAME)
    bom_bytes = b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8")
    with zipfile.ZipFile(cbz, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("__MACOSX/KomaBubbles.json", "{}")
        zf.writestr("__MACOSX/001.png", _img_bytes(10, 10))
        zf.writestr("sub/komabubbles.json", bom_bytes)
        zf.writestr("folder/", b"")
        zf.writestr("001.png", _img_bytes(16, 20))
        zf.writestr("002.png", b"corrupt image bytes")

    assert list_cbz_image_entries(cbz) == ["001.png", "002.png"]
    loaded = read_embedded_bubbles_json(cbz)
    assert loaded is not None
    assert loaded["schema_version"] == SCHEMA_VERSION

    with zipfile.ZipFile(cbz, "r") as zf:
        img = open_cbz_page_image(zf, "001.png")
        assert img.mode == "RGB"
        assert img.size == (16, 20)
        with pytest.raises(ValueError):
            open_cbz_page_image(zf, "002.png")

    # Sidecar with UTF-8 BOM loads cleanly
    sidecar = tmp_path / "bom.bubbles.json"
    sidecar.write_bytes(bom_bytes)
    assert load_bubble_map(sidecar, expected_pages=1) is not None

    # Re-writing embedded JSON strips subfolder copies and leaves only root KomaBubbles.json
    write_embedded_bubbles_json_atomic(cbz, payload)
    with zipfile.ZipFile(cbz, "r") as zf:
        json_names = [n for n in zf.namelist() if n.lower().endswith("komabubbles.json")]
        assert json_names == [EMBEDDED_FILENAME]

    # Encrypted entry (flag_bits & 0x1) is skipped by list_cbz_image_entries
    enc_cbz = tmp_path / "enc.cbz"
    with zipfile.ZipFile(enc_cbz, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("plain.png", _img_bytes(10, 10))
        zf.writestr("secret.png", _img_bytes(10, 10))
    data = bytearray(enc_cbz.read_bytes())
    # Set bit 0 (encrypted) in both local header and central directory header for secret.png
    lfh = data.find(b"PK\x03\x04", 1)
    assert lfh != -1
    flags = struct.unpack_from("<H", data, lfh + 6)[0]
    struct.pack_into("<H", data, lfh + 6, flags | 0x1)
    cdh = data.find(b"PK\x01\x02")
    cdh2 = data.find(b"PK\x01\x02", cdh + 1)
    assert cdh2 != -1
    cflags = struct.unpack_from("<H", data, cdh2 + 8)[0]
    struct.pack_into("<H", data, cdh2 + 8, cflags | 0x1)
    enc_cbz.write_bytes(bytes(data))
    assert list_cbz_image_entries(enc_cbz) == ["plain.png"]


def test_filter_free_text_vertical_stack_and_missing_only(tmp_path: Path):
    raw = [
        {"x": 0.10, "y": 0.10, "w": 0.10, "h": 0.05, "kind": "text_free", "conf": 0.80},  # area 0.005, ar 2.0 -> keep
        {"x": 0.30, "y": 0.10, "w": 0.05, "h": 0.02, "kind": "text_free", "conf": 0.90},  # area 0.001 -> drop
        {"x": 0.50, "y": 0.10, "w": 0.50, "h": 0.05, "kind": "text_free", "conf": 0.90},  # ar 10.0 -> drop
        {"x": 0.10, "y": 0.40, "w": 0.10, "h": 0.05, "kind": "text_free", "conf": 0.50},  # conf < 0.55 -> drop
    ]
    out = filter_and_deduplicate_detections(raw, include_free_text=True)
    assert len(out) == 1
    assert out[0]["x"] == 0.10

    # Vertically stacked bubbles in same column stay top-to-bottom within RTL column ordering
    bubbles = [
        {"x": 0.70, "y": 0.40, "w": 0.18, "h": 0.12, "kind": "bubble", "conf": 0.9},  # right col bottom
        {"x": 0.72, "y": 0.10, "w": 0.15, "h": 0.12, "kind": "bubble", "conf": 0.9},  # right col top
        {"x": 0.20, "y": 0.20, "w": 0.18, "h": 0.12, "kind": "bubble", "conf": 0.9},  # left col
    ]
    ordered = reorder_page_bubbles(bubbles, [(0.05, 0.05, 0.90, 0.90)], page_w=800, page_h=1200, direction="rtl")
    assert [(b["x"], b["y"]) for b in ordered] == [(0.72, 0.10), (0.70, 0.40), (0.20, 0.20)]

    # missing_only keeps existing pages even if unedited, fills only missing page keys
    existing = make_empty_bubble_map(source_pages=2)
    existing["pages"]["1"] = {"w": 100, "h": 140, "spread": False, "edited": False, "bubbles": []}
    fresh = {
        "1": {"w": 100, "h": 140, "spread": False, "edited": False, "bubbles": [{"x": 0.2, "y": 0.2, "w": 0.1, "h": 0.1, "kind": "bubble", "conf": 0.8}]},
        "2": {"w": 100, "h": 140, "spread": False, "edited": False, "bubbles": [{"x": 0.3, "y": 0.3, "w": 0.1, "h": 0.1, "kind": "bubble", "conf": 0.8}]},
    }
    merged = merge_scan_pages(existing, fresh, source_pages=2, direction="rtl", scan_mode="missing_only")
    assert merged["pages"]["1"]["bubbles"] == []
    assert len(merged["pages"]["2"]["bubbles"]) == 1

    # ensure_directories creates models_dir
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    cfg.ensure_directories()
    assert cfg.models_dir.is_dir()


def test_clamp_bubble_drops_sub_rounding_zero_boxes_and_bounds_edge_sum():
    # Sub-1e-6 dimensions must be dropped after rounding (no ZeroDivisionError on text_free aspect ratio)
    raw = [
        {"x": 0.1, "y": 0.1, "w": 0.1, "h": 2e-7, "kind": "text_free", "conf": 0.95},
        {"x": 0.2, "y": 0.2, "w": 2e-7, "h": 0.1, "kind": "bubble", "conf": 0.95},
        # Raw x and w would independently round up so x + w == 1.000001
        {"x": 0.1000006, "y": 0.2000006, "w": 0.8999996, "h": 0.7999996, "kind": "bubble", "conf": 0.90},
    ]
    out = filter_and_deduplicate_detections(raw, include_free_text=True)
    assert len(out) == 1
    assert out[0]["x"] + out[0]["w"] <= 1.0
    assert out[0]["y"] + out[0]["h"] <= 1.0

    # validate_bubble_map enforces the same post-rounding positive invariant
    bmap = make_empty_bubble_map(source_pages=1)
    bmap["pages"]["1"] = {"w": 100, "h": 140, "spread": False, "edited": False, "bubbles": raw}
    validated = validate_bubble_map(bmap, expected_pages=1)
    assert validated is not None
    bubbles = validated["pages"]["1"]["bubbles"]
    assert len(bubbles) == 1
    assert bubbles[0]["w"] > 0.0 and bubbles[0]["h"] > 0.0
    assert bubbles[0]["x"] + bubbles[0]["w"] <= 1.0
    assert bubbles[0]["y"] + bubbles[0]["h"] <= 1.0


def test_two_step_crop_and_rotate_cw_90_projection(tmp_path: Path):
    from PIL import ImageDraw

    from komahub.models import SpreadMode
    from komahub.services.bubbles_core import transform_bubbles_for_page
    from komahub.services.imaging import PageGeometryMeta, process_page_image_with_meta

    # 600x800 image: 40px black scanner border + 40px white margin + mid-gray inner content
    page_path = tmp_path / "two_step.png"
    img = Image.new("RGB", (600, 800), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 559, 759], fill=(255, 255, 255))
    draw.rectangle([80, 80, 519, 719], fill=(90, 110, 130))
    img.save(page_path, format="PNG")

    results = process_page_image_with_meta(
        page_path,
        auto_crop=True,
        crop_threshold=244,
        spread_mode=SpreadMode.KEEP,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        max_width=None,
        max_height=None,
        crop_black_borders=True,
        slice_webtoon=True,  # Non-webtoon page must stay split_kind="none"
    )
    assert len(results) == 1
    cropped_img, meta = results[0]
    assert meta.split_kind == "none"
    assert meta.rotated_cw_90 is False
    cx0, cy0, cx1, cy1 = meta.crop_box
    # Both 40px black border and 40px white margin were composed (minus 6px safe pad)
    assert 0.11 <= cx0 <= 0.135
    assert 0.08 <= cy0 <= 0.105
    assert 0.865 <= cx1 <= 0.89
    assert 0.895 <= cy1 <= 0.92
    assert cropped_img.width == pytest.approx(600 * (cx1 - cx0), abs=2)
    assert cropped_img.height == pytest.approx(800 * (cy1 - cy0), abs=2)

    inner_bubble = {"x": 0.25, "y": 0.25, "w": 0.20, "h": 0.15, "kind": "bubble", "conf": 0.9}
    margin_bubble = {"x": 0.01, "y": 0.01, "w": 0.04, "h": 0.04, "kind": "bubble", "conf": 0.8}
    mapped = transform_bubbles_for_page([inner_bubble, margin_bubble], meta)
    assert mapped is not None
    assert len(mapped) == 1
    cw = cx1 - cx0
    ch = cy1 - cy0
    assert mapped[0]["x"] == pytest.approx((0.25 - cx0) / cw, abs=1e-4)
    assert mapped[0]["y"] == pytest.approx((0.25 - cy0) / ch, abs=1e-4)
    assert mapped[0]["w"] == pytest.approx(0.20 / cw, abs=1e-4)
    assert mapped[0]["h"] == pytest.approx(0.15 / ch, abs=1e-4)

    # Degenerate crop_box must never divide by zero
    degen = PageGeometryMeta(crop_box=(0.5, 0.5, 0.5, 0.5), split_kind="none", rotated_cw_90=False)
    assert transform_bubbles_for_page([inner_bubble], degen) == []

    # SpreadMode.ROTATE rotates 90 deg CW: (x, y, w, h) -> (1 - y - h, x, h, w)
    spread_path = tmp_path / "spread.png"
    spread = Image.new("RGB", (1200, 600), (120, 120, 120))
    spread.save(spread_path, format="PNG")
    rot_results = process_page_image_with_meta(
        spread_path,
        auto_crop=False,
        crop_threshold=244,
        spread_mode=SpreadMode.ROTATE,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        max_width=None,
        max_height=None,
    )
    assert len(rot_results) == 1
    rot_img, rot_meta = rot_results[0]
    assert rot_img.size == (600, 1200)
    assert rot_meta.rotated_cw_90 is True
    assert rot_meta.split_kind == "none"
    rot_mapped = transform_bubbles_for_page(
        [{"x": 0.10, "y": 0.20, "w": 0.30, "h": 0.15, "kind": "manual", "conf": 1.0}],
        rot_meta,
    )
    assert rot_mapped is not None
    assert len(rot_mapped) == 1
    assert rot_mapped[0]["x"] == pytest.approx(1.0 - 0.20 - 0.15, abs=1e-5)
    assert rot_mapped[0]["y"] == pytest.approx(0.10, abs=1e-5)
    assert rot_mapped[0]["w"] == pytest.approx(0.15, abs=1e-5)
    assert rot_mapped[0]["h"] == pytest.approx(0.30, abs=1e-5)

    # SpreadMode.SPLIT_RTL emits spread_right then spread_left across x = 0.5
    rtl_results = process_page_image_with_meta(
        spread_path,
        auto_crop=False,
        crop_threshold=244,
        spread_mode=SpreadMode.SPLIT_RTL,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        max_width=None,
        max_height=None,
    )
    assert [m.split_kind for _, m in rtl_results] == ["spread_right", "spread_left"]
    split_bubbles = [
        {"x": 0.10, "y": 0.20, "w": 0.10, "h": 0.15, "kind": "bubble", "conf": 0.9},  # left only
        {"x": 0.70, "y": 0.30, "w": 0.10, "h": 0.15, "kind": "bubble", "conf": 0.9},  # right only
        {"x": 0.45, "y": 0.50, "w": 0.10, "h": 0.10, "kind": "bubble", "conf": 0.9},  # straddles 0.5
    ]
    right_mapped = transform_bubbles_for_page(split_bubbles, rtl_results[0][1])
    left_mapped = transform_bubbles_for_page(split_bubbles, rtl_results[1][1])
    assert right_mapped is not None and left_mapped is not None
    assert len(right_mapped) == 2
    assert right_mapped[0]["x"] == pytest.approx(0.40, abs=1e-5)
    assert right_mapped[0]["w"] == pytest.approx(0.20, abs=1e-5)
    assert right_mapped[1]["x"] == pytest.approx(0.0, abs=1e-5)
    assert right_mapped[1]["w"] == pytest.approx(0.10, abs=1e-5)
    assert len(left_mapped) == 2
    assert left_mapped[0]["x"] == pytest.approx(0.20, abs=1e-5)
    assert left_mapped[0]["w"] == pytest.approx(0.20, abs=1e-5)
    assert left_mapped[1]["x"] == pytest.approx(0.90, abs=1e-5)
    assert left_mapped[1]["w"] == pytest.approx(0.10, abs=1e-5)

    # Tall webtoon strip returns split_kind="webtoon_slice" -> transform returns None
    webtoon_path = tmp_path / "webtoon.png"
    Image.new("RGB", (400, 2000), (200, 200, 200)).save(webtoon_path, format="PNG")
    wt_results = process_page_image_with_meta(
        webtoon_path,
        auto_crop=False,
        crop_threshold=244,
        spread_mode=SpreadMode.KEEP,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        max_width=400,
        max_height=560,
        slice_webtoon=True,
    )
    assert len(wt_results) > 1
    assert all(m.split_kind == "webtoon_slice" for _, m in wt_results)
    assert transform_bubbles_for_page([inner_bubble], wt_results[0][1]) is None

    # Panel split into 2 panels returns split_kind="panel_split" -> transform returns None
    panel_path = tmp_path / "panels.png"
    pimg = Image.new("RGB", (600, 900), (255, 255, 255))
    pdraw = ImageDraw.Draw(pimg)
    pdraw.rectangle([30, 30, 570, 400], fill=(30, 30, 30))
    pdraw.rectangle([30, 480, 570, 870], fill=(30, 30, 30))
    pimg.save(panel_path, format="PNG")
    panel_results = process_page_image_with_meta(
        panel_path,
        auto_crop=False,
        crop_threshold=244,
        spread_mode=SpreadMode.KEEP,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        max_width=None,
        max_height=None,
        panel_split=True,
    )
    assert len(panel_results) == 2
    assert all(m.split_kind == "panel_split" for _, m in panel_results)
    assert transform_bubbles_for_page([inner_bubble], panel_results[0][1]) is None


def test_page_editor_sync_updates_chapter_bubbles(tmp_path: Path):
    from komahub.db import Database
    from komahub.services.bubbles_core import sync_chapter_bubbles_on_rotate
    from komahub.services.page_editor import (
        delete_chapter_pages,
        reorder_chapter_pages,
        rotate_chapter_page,
    )

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    cfg.ensure_directories()
    db = Database(cfg.db_path)
    series = db.create_series(title="Sync Test")
    ch_dir = cfg.library_dir / f"series_{series['id']}" / "ch_1"
    ch_dir.mkdir(parents=True)
    for idx, color in enumerate(((200, 0, 0), (0, 200, 0), (0, 0, 200)), start=1):
        Image.new("RGB", (400, 600), color).save(ch_dir / f"{idx:04d}.png", format="PNG")
    chapter = db.create_chapter(
        series_id=series["id"],
        number="1",
        folder_path=str(ch_dir),
        page_count=3,
        size_bytes=100,
    )

    # No-op when bubbles.json does not exist
    reorder_chapter_pages(db, chapter["id"], [0, 1, 2])
    assert not (ch_dir / "bubbles.json").exists()

    bmap = make_empty_bubble_map(source_pages=3, direction="rtl")
    bmap["manually_edited"] = True
    bmap["pages"] = {
        "1": {
            "w": 400,
            "h": 600,
            "spread": False,
            "edited": True,
            "bubbles": [{"x": 0.10, "y": 0.20, "w": 0.30, "h": 0.15, "kind": "manual", "conf": 1.0}],
        },
        "2": {
            "w": 400,
            "h": 600,
            "spread": False,
            "edited": False,
            "bubbles": [{"x": 0.50, "y": 0.50, "w": 0.10, "h": 0.10, "kind": "bubble", "conf": 0.8}],
        },
        "3": {
            "w": 400,
            "h": 600,
            "spread": False,
            "edited": False,
            "bubbles": [{"x": 0.20, "y": 0.30, "w": 0.10, "h": 0.10, "kind": "bubble", "conf": 0.9}],
        },
    }
    save_bubble_map_atomic(ch_dir / "bubbles.json", bmap)

    # Reorder: old page 2 -> 1, old page 3 -> 2, old page 1 (edited) -> 3
    reorder_chapter_pages(db, chapter["id"], [1, 2, 0])
    after_reorder = load_bubble_map(ch_dir / "bubbles.json", expected_pages=3)
    assert after_reorder is not None
    assert after_reorder["pages"]["1"]["bubbles"][0]["x"] == 0.50
    assert after_reorder["pages"]["2"]["bubbles"][0]["x"] == 0.20
    assert after_reorder["pages"]["3"]["edited"] is True
    assert after_reorder["pages"]["3"]["bubbles"][0]["x"] == 0.10

    # Rotate new page index 2 ("3") by 90 deg CW
    rotate_chapter_page(db, chapter["id"], 2, degrees=90)
    after_rotate = load_bubble_map(ch_dir / "bubbles.json", expected_pages=3)
    assert after_rotate is not None
    rot_page = after_rotate["pages"]["3"]
    assert rot_page["w"] == 600
    assert rot_page["h"] == 400
    assert rot_page["spread"] is True
    assert rot_page["edited"] is True
    rb = rot_page["bubbles"][0]
    assert rb["x"] == pytest.approx(1.0 - 0.20 - 0.15, abs=1e-5)
    assert rb["y"] == pytest.approx(0.10, abs=1e-5)
    assert rb["w"] == pytest.approx(0.15, abs=1e-5)
    assert rb["h"] == pytest.approx(0.30, abs=1e-5)

    # Delete index 0 ("1"): old "2" -> "1", old "3" (edited+rotated) -> "2", source_pages -> 2
    delete_chapter_pages(db, chapter["id"], [0])
    after_delete = load_bubble_map(ch_dir / "bubbles.json", expected_pages=2)
    assert after_delete is not None
    assert after_delete["source_pages"] == 2
    assert after_delete["manually_edited"] is True
    assert set(after_delete["pages"].keys()) == {"1", "2"}
    assert after_delete["pages"]["1"]["bubbles"][0]["x"] == 0.20
    assert after_delete["pages"]["2"]["edited"] is True
    assert after_delete["pages"]["2"]["w"] == 600
    assert after_delete["pages"]["2"]["h"] == 400

    # Verify 180 and 270 CW rotation helpers too
    sync_chapter_bubbles_on_rotate(ch_dir, 1, 270)
    after_270 = load_bubble_map(ch_dir / "bubbles.json", expected_pages=2)
    assert after_270 is not None
    b270 = after_270["pages"]["2"]["bubbles"][0]
    assert after_270["pages"]["2"]["w"] == 400
    assert after_270["pages"]["2"]["h"] == 600
    assert b270["x"] == pytest.approx(0.10, abs=1e-5)
    assert b270["y"] == pytest.approx(0.20, abs=1e-5)
    assert b270["w"] == pytest.approx(0.30, abs=1e-5)
    assert b270["h"] == pytest.approx(0.15, abs=1e-5)

    sync_chapter_bubbles_on_rotate(ch_dir, 0, 180)
    after_180 = load_bubble_map(ch_dir / "bubbles.json", expected_pages=2)
    assert after_180 is not None
    b180 = after_180["pages"]["1"]["bubbles"][0]
    assert b180["x"] == pytest.approx(0.70, abs=1e-5)
    assert b180["y"] == pytest.approx(0.60, abs=1e-5)
    assert b180["w"] == pytest.approx(0.10, abs=1e-5)
    assert b180["h"] == pytest.approx(0.10, abs=1e-5)


def test_importer_extracts_embedded_komabubbles_json(tmp_path: Path):
    from komahub.db import Database
    from komahub.services.importer import import_archive_file

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    cfg.ensure_directories()
    db = Database(cfg.db_path)

    # Valid CBZ with UTF-8 BOM KomaBubbles.json and MuPDF-ordered filenames (page-1 before page01;
    # natural_sort_key would sort page01 before page-1 because 'page' < 'page-')
    cbz_ok = tmp_path / "Demo - Cap 01.cbz"
    red_bytes = _img_bytes(40, 60, "PNG")
    blue_buf = io.BytesIO()
    Image.new("RGB", (40, 60), (0, 0, 255)).save(blue_buf, format="PNG")
    blue_bytes = blue_buf.getvalue()

    payload = make_empty_bubble_map(source_pages=2, direction="rtl")
    payload["manually_edited"] = True
    payload["pages"] = {
        "1": {
            "w": 40,
            "h": 60,
            "spread": False,
            "edited": True,
            "bubbles": [{"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2, "kind": "manual", "conf": 1.0}],
        },
        "2": {
            "w": 40,
            "h": 60,
            "spread": False,
            "edited": False,
            "bubbles": [{"x": 0.5, "y": 0.5, "w": 0.2, "h": 0.2, "kind": "bubble", "conf": 0.85}],
        },
    }
    bom_json = b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8")
    with zipfile.ZipFile(cbz_ok, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("page01.png", red_bytes)
        zf.writestr("page-1.png", blue_bytes)
        zf.writestr("__MACOSX/KomaBubbles.json", "{}")
        zf.writestr("sub/komabubbles.json", bom_json)

    _series, chapter = import_archive_file(cfg, db, cbz_ok)
    ch_dir = Path(chapter["folder_path"])
    assert (ch_dir / "0001.png").read_bytes() == blue_bytes
    assert (ch_dir / "0002.png").read_bytes() == red_bytes
    saved = load_bubble_map(ch_dir / "bubbles.json", expected_pages=2)
    assert saved is not None
    assert saved["manually_edited"] is True
    assert saved["pages"]["1"]["bubbles"][0]["x"] == 0.1
    assert saved["pages"]["2"]["bubbles"][0]["x"] == 0.5

    # Mismatched source_pages must NOT write bubbles.json
    cbz_stale = tmp_path / "Demo - Cap 02.cbz"
    stale_payload = make_empty_bubble_map(source_pages=99, direction="rtl")
    with zipfile.ZipFile(cbz_stale, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("001.png", red_bytes)
        zf.writestr("002.png", blue_bytes)
        zf.writestr(EMBEDDED_FILENAME, json.dumps(stale_payload))

    _series2, chapter2 = import_archive_file(cfg, db, cbz_stale)
    assert not (Path(chapter2["folder_path"]) / "bubbles.json").exists()


def test_path_lock_serializes_and_evicts_entries(tmp_path: Path):
    import threading
    import time

    from komahub.services import bubbles_core

    target = tmp_path / "lock_target.cbz"
    active = 0
    max_active = 0
    guard = threading.Lock()

    def worker():
        nonlocal active, max_active
        with bubbles_core.path_lock(target):
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.02)
            with guard:
                active -= 1

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert max_active == 1
    assert bubbles_core._PATH_LOCKS == {}


def test_read_embedded_bubbles_json_rejects_oversized_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from komahub.services import cbz_loader

    cbz = tmp_path / "huge_json.cbz"
    payload = make_empty_bubble_map(source_pages=1, direction="rtl")
    with zipfile.ZipFile(cbz, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(EMBEDDED_FILENAME, json.dumps(payload))

    assert read_embedded_bubbles_json(cbz) is not None
    monkeypatch.setattr(cbz_loader, "_MAX_EMBEDDED_JSON_BYTES", 16)
    assert read_embedded_bubbles_json(cbz) is None


def test_importer_parity_skips_encrypted_nested_macosx_and_accepts_mupdf_exts(tmp_path: Path):
    from komahub.db import Database
    from komahub.services.importer import import_archive_file

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    cfg.ensure_directories()
    db = Database(cfg.db_path)

    ppm_bytes = _img_bytes(20, 30, "PPM")
    png_bytes = _img_bytes(20, 30, "PNG")
    payload = make_empty_bubble_map(source_pages=2, direction="rtl")
    payload["pages"]["1"] = {
        "w": 20,
        "h": 30,
        "spread": False,
        "edited": True,
        "bubbles": [{"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2, "kind": "manual", "conf": 1.0}],
    }

    cbz = tmp_path / "Parity - Cap 01.cbz"
    with zipfile.ZipFile(cbz, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("001.png", png_bytes)
        zf.writestr("002.ppm", ppm_bytes)
        zf.writestr("nested/__MACOSX/003.png", png_bytes)
        zf.writestr("secret.png", png_bytes)
        zf.writestr(EMBEDDED_FILENAME, json.dumps(payload))

    # Mark secret.png (4th entry, index 3) as encrypted (flag_bits & 0x1)
    data = bytearray(cbz.read_bytes())
    lfh = -1
    for _ in range(4):
        lfh = data.find(b"PK\x03\x04", lfh + 1)
    assert lfh != -1
    struct.pack_into("<H", data, lfh + 6, struct.unpack_from("<H", data, lfh + 6)[0] | 0x1)
    cdh = -1
    for _ in range(4):
        cdh = data.find(b"PK\x01\x02", cdh + 1)
    assert cdh != -1
    struct.pack_into("<H", data, cdh + 8, struct.unpack_from("<H", data, cdh + 8)[0] | 0x1)
    cbz.write_bytes(bytes(data))

    _series, chapter = import_archive_file(cfg, db, cbz)
    assert chapter["page_count"] == 2
    saved = load_bubble_map(Path(chapter["folder_path"]) / "bubbles.json", expected_pages=2)
    assert saved is not None
    assert saved["pages"]["1"]["bubbles"][0]["kind"] == "manual"


