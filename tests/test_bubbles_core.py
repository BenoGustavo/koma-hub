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

