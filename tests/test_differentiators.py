from __future__ import annotations

import hashlib
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from komahub.config import Settings
from komahub.main import create_app
from komahub.services.imaging import (
    auto_crop_margins,
    quantize_eink_4bit,
    slice_webtoon_smart,
)


def _save_png(path: Path, size=(800, 1100), bg=(255, 255, 255), fg=(40, 80, 180)) -> Path:
    img = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([w // 8, h // 8, w - w // 8, h - h // 8], fill=fg, outline=(0, 0, 0), width=4)
    img.save(path, format="PNG")
    return path


def test_black_scanner_border_crop_and_eink_4bit():
    # Outer 60px black scanner border + 60px white margin + inner artwork
    img = Image.new("RGB", (800, 1000), (8, 8, 8))
    draw = ImageDraw.Draw(img)
    draw.rectangle([60, 60, 740, 940], fill=(255, 255, 255))
    draw.rectangle([140, 140, 660, 860], fill=(90, 90, 90), outline=(0, 0, 0), width=5)

    cropped = auto_crop_margins(img, threshold=245, pad=4, crop_black_borders=True)
    assert cropped.width < 580
    assert cropped.height < 780

    # E-Ink 4-bit quantization (exact <= 16 gray levels)
    grad = Image.new("L", (256, 64))
    for x in range(256):
        for y in range(64):
            grad.putpixel((x, y), x)
    q_nodither = quantize_eink_4bit(grad, dither=False)
    unique_levels = set(q_nodither.tobytes())
    assert len(unique_levels) <= 16

    q_dither = quantize_eink_4bit(grad, dither=True)
    assert q_dither.mode == "P"


def test_smart_gutter_aware_webtoon_slicer():
    # Build a 600x2600 tall webtoon with 3 busy panels separated by clean white gutters
    # Panel 1: y=20..780 | Gutter 1: y=781..860 | Panel 2: y=861..1640 | Gutter 2: y=1641..1720 | Panel 3: y=1721..2560
    strip = Image.new("RGB", (600, 2600), (255, 255, 255))
    draw = ImageDraw.Draw(strip)
    for y0, y1 in [(20, 780), (861, 1640), (1721, 2560)]:
        draw.rectangle([20, y0, 580, y1], fill=(120, 140, 180), outline=(10, 10, 10), width=5)
        for stripe in range(y0 + 20, y1 - 20, 30):
            draw.line([30, stripe, 570, stripe], fill=(20, 20, 20), width=4)

    slices = slice_webtoon_smart(strip, target_aspect=1.35)
    assert len(slices) == 3
    # First cut should fall inside Gutter 1 (781..860), second inside Gutter 2 (1641..1720)
    cut1 = slices[0].height
    cut2 = slices[0].height + slices[1].height
    assert 780 <= cut1 <= 862
    assert 1640 <= cut2 <= 1722


def test_health_inspector_preview_custom_presets_batch_jobs_kosync_watch_and_usb(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    client = TestClient(app)

    # 1. Create a series with Chapters 1, 2, 4, 4 (missing 3, duplicate 4) + 1 corrupt file + 1 webtoon strip
    src = tmp_path / "SeriesHealth"
    for cname in ["Cap 01", "Cap 02", "Cap 04"]:
        d = src / cname
        d.mkdir(parents=True)
        _save_png(d / "001.png")
        _save_png(d / "002.png")

    # Add a tall webtoon page in Cap 02
    _save_png(src / "Cap 02" / "003.png", size=(600, 2200))

    imp = client.post("/api/import/local", json={"path": str(src), "series_title": "Orange Test"})
    assert imp.status_code == 200
    series_id = imp.json()["series"]["id"]
    chapters = imp.json()["chapters"]
    assert len(chapters) == 3

    # Add a duplicate Chapter 4 with 1 corrupt PNG file
    dup_dir = tmp_path / "DupCh4"
    dup_dir.mkdir()
    _save_png(dup_dir / "001.png")
    (dup_dir / "002.png").write_bytes(b"NOT_A_VALID_PNG_IMAGE")
    imp2 = client.post(
        "/api/import/local",
        json={"path": str(dup_dir), "series_id": series_id, "chapter_number": "4"},
    )
    assert imp2.status_code == 200

    # 2. Run Collection Health Inspector
    health = client.get(f"/api/series/{series_id}/health")
    assert health.status_code == 200
    h = health.json()
    assert h["missing_chapters"] == [3]
    assert "4" in h["duplicate_chapters"]
    assert len(h["corrupt_pages"]) == 1
    assert h["webtoon_pages_detected"] == 1
    assert h["score"] < 80

    # Delete the corrupt duplicate chapter so batch conversion runs cleanly
    dup_ch_id = imp2.json()["chapters"][0]["id"]
    assert client.delete(f"/api/chapters/{dup_ch_id}").status_code == 200

    # 3. Live Before/After E-Ink Preview
    ch1_id = chapters[0]["id"]
    prev = client.post(
        "/api/convert/preview",
        json={
            "chapter_id": ch1_id,
            "page_index": 0,
            "preset_id": "koreader",
            "eink_4bit": True,
            "dither": True,
            "image_encoding": "png",
        },
    )
    assert prev.status_code == 200
    pv = prev.json()
    assert pv["before"]["data_uri"].startswith("data:image/")
    assert pv["after_pages"][0]["data_uri"].startswith("data:image/png;base64,")
    assert pv["pages_generated"] == 1

    # 4. Save & use a Custom Device Preset
    cp = client.post(
        "/api/presets/custom",
        json={
            "name": "Boox Palma",
            "description": "E-Ink portátil",
            "target_width": 824,
            "target_height": 1648,
            "grayscale": True,
            "eink_4bit": True,
            "dither": True,
            "image_encoding": "webp",
            "default_output_format": "cbz",
        },
    )
    assert cp.status_code == 201
    custom_preset_id = cp.json()["id"]
    all_presets = client.get("/api/presets").json()
    assert any(p["id"] == custom_preset_id and p["is_custom"] for p in all_presets)

    # 5. Batch Volume Plan & Async Job Queue
    plan_res = client.post(
        "/api/convert/batch-plan",
        json={
            "series_id": series_id,
            "chapters_per_volume": 2,
            "output_format": "cbz",
            "preset_id": custom_preset_id,
        },
    )
    assert plan_res.status_code == 200
    assert plan_res.json()["volume_count"] == 2  # Vol 01 (2 ch), Vol 02 (1 ch)

    job_res = client.post(
        "/api/convert/batch",
        json={
            "series_id": series_id,
            "chapters_per_volume": 2,
            "output_format": "cbz",
            "preset_id": custom_preset_id,
        },
    )
    assert job_res.status_code == 202
    job_id = job_res.json()["id"]

    # Wait briefly for background job completion
    final_job = None
    for _ in range(60):
        final_job = client.get(f"/api/jobs/{job_id}").json()
        if final_job["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)

    assert final_job is not None
    assert final_job["status"] == "completed", final_job
    assert len(final_job["result_export_ids"]) == 2

    # Verify export metadata includes kosync_hash and original_size
    exports = client.get(f"/api/exports?series_id={series_id}").json()
    assert len(exports) == 2
    first_export = exports[0]
    assert len(first_export["kosync_hash"]) == 32
    assert first_export["original_size"] > 0

    # 6. Native KOReader Progress Sync Protocol (/kosync/*)
    pw_md5 = hashlib.md5(b"segredo").hexdigest()
    assert client.post("/kosync/users/create", json={"username": "gusta", "password": pw_md5}).status_code == 201
    headers = {"x-auth-user": "gusta", "x-auth-key": pw_md5}
    assert client.get("/kosync/users/auth", headers=headers).status_code == 200

    put_sync = client.put(
        "/kosync/syncs/progress",
        headers=headers,
        json={
            "document": first_export["kosync_hash"],
            "progress": "14",
            "percentage": 0.65,
            "device": "Kindle KOReader",
            "device_id": "kr-01",
        },
    )
    assert put_sync.status_code == 200

    get_sync = client.get(f"/kosync/syncs/progress/{first_export['kosync_hash']}", headers=headers)
    assert get_sync.status_code == 200
    assert get_sync.json()["percentage"] == 0.65

    activity = client.get("/api/kosync/activity").json()
    assert len(activity) == 1
    assert activity[0]["export_title"] == first_export["title"]

    # 7. Built-in Web Reader Progress
    prog = client.put(
        "/api/progress",
        json={"series_id": series_id, "chapter_id": ch1_id, "page_index": 1, "total_pages": 2, "mode": "rtl"},
    )
    assert prog.status_code == 200
    assert prog.json()["percent"] == 100.0
    assert len(client.get(f"/api/progress/{series_id}").json()) == 1

    # 8. Watch Folder Auto-Import with SHA-256 Deduplication
    watch_cbz = settings.watch_dir / "WatchManga - Cap 01.cbz"
    with zipfile.ZipFile(watch_cbz, "w") as zf:
        tmp_img = tmp_path / "w1.png"
        _save_png(tmp_img)
        zf.write(tmp_img, arcname="001.png")

    scan1 = client.post("/api/watch/scan", json={})
    assert scan1.status_code == 200
    assert scan1.json()["imported_count"] == 1
    assert scan1.json()["skipped_count"] == 0

    scan2 = client.post("/api/watch/scan", json={})
    assert scan2.status_code == 200
    assert scan2.json()["imported_count"] == 0
    assert scan2.json()["skipped_count"] == 1

    # 9. USB / Local Folder Export Target & Direct Copy
    usb_dir = tmp_path / "FakeKoboUSB"
    usb_dir.mkdir()
    tgt = client.post("/api/targets", json={"name": "Kobo Teste USB", "path": str(usb_dir)})
    assert tgt.status_code == 201
    target_id = tgt.json()["id"]

    copy_res = client.post(
        "/api/exports/copy",
        json={"target_id": target_id, "export_ids": [first_export["id"]]},
    )
    assert copy_res.status_code == 200
    assert copy_res.json()["copied_count"] == 1
    copied_path = Path(copy_res.json()["files"][0]["destination"])
    assert copied_path.exists()

    # Cleanup custom preset
    assert client.delete(f"/api/presets/custom/{custom_preset_id}").status_code == 200
