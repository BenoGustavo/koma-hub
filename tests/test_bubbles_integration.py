from __future__ import annotations

import importlib.metadata
import io
import subprocess
import sys
import threading
import time
import types
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from komahub.config import Settings
from komahub.services.bubbles import (
    BUBBLE_MODEL_ID,
    GPU_LOCK,
    PANEL_MODEL_FILENAME,
    PANEL_MODEL_REPO,
    RtDetrYoloBackend,
    ScanCancelledError,
    detect_page_bubbles,
    download_bubble_models,
    get_bubble_ai_status,
    scan_cbz_file,
    scan_cbz_path,
    scan_chapter_bubbles,
)
from komahub.services.bubbles_core import (
    load_bubble_map,
    save_bubble_map_atomic,
    sidecar_path_for_cbz,
)


class _FakeBackend:
    engine_name = "mock-detector"

    def __init__(self, delay: float = 0.0, boxes=None, panels=None) -> None:
        self.calls = 0
        self.delay = delay
        self.active = 0
        self.max_concurrent = 0
        self._boxes = boxes
        self._panels = panels

    def detect(self, image: Image.Image):
        self.active += 1
        self.max_concurrent = max(self.max_concurrent, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            self.calls += 1
            boxes = (
                self._boxes
                if self._boxes is not None
                else [{"x": 0.6, "y": 0.1, "w": 0.25, "h": 0.2, "kind": "bubble", "conf": 0.91}]
            )
            panels = self._panels if self._panels is not None else [(0.05, 0.05, 0.9, 0.9)]
            return (list(boxes), list(panels))
        finally:
            self.active -= 1


def _make_cbz(path: Path, n_pages: int = 3) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        for i in range(1, n_pages + 1):
            buf = io.BytesIO()
            Image.new("RGB", (400, 600), (245, 245, 245)).save(buf, format="WEBP")
            zf.writestr(f"{i:04d}.webp", buf.getvalue())


def _make_chapter_folder(folder: Path, n_pages: int = 3) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(1, n_pages + 1):
        Image.new("RGB", (400, 600), (240, 240, 240)).save(folder / f"{i:04d}.png")


def test_lazy_imports_do_not_load_heavy_ai_packages():
    for mod in (
        "torch",
        "torchvision",
        "transformers",
        "ultralytics",
        "huggingface_hub",
        "safetensors",
    ):
        assert mod not in sys.modules, f"{mod} should not be imported eagerly"


def test_status_reports_gracefully_without_crashing(tmp_path: Path):
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    st = get_bubble_ai_status(cfg)
    assert set(st.keys()) >= {
        "available",
        "device",
        "gpu_name",
        "vram_gb",
        "cuda_warning",
        "models_ready",
        "missing_packages",
        "engine",
    }
    assert st["device"] in ("cuda", "cpu", "unavailable")


def test_status_checks_version_floors_cuda_warning_and_models_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    rtdetr_dir = cfg.models_dir / "rtdetr-v2"
    panels_dir = cfg.models_dir / "panels"
    rtdetr_dir.mkdir(parents=True)
    panels_dir.mkdir(parents=True)
    (rtdetr_dir / "config.json").write_text("{}", encoding="utf-8")
    (rtdetr_dir / "model.safetensors").write_bytes(b"weights")
    (panels_dir / PANEL_MODEL_FILENAME).write_bytes(b"pt")

    versions = {
        "torch": "2.2.0",  # below 2.3.0
        "torchvision": "0.18.0",
        "transformers": "4.49.0",
        "ultralytics": "8.3.77",  # below 8.3.78
        "huggingface-hub": "0.24.0",
        "safetensors": "0.4.3",
    }

    def fake_version(name: str) -> str:
        if name not in versions:
            raise importlib.metadata.PackageNotFoundError(name)
        return versions[name]

    fake_torch = types.ModuleType("torch")
    fake_cuda = types.SimpleNamespace(is_available=lambda: False)
    fake_torch.cuda = fake_cuda

    monkeypatch.setattr(importlib.metadata, "version", fake_version)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr("shutil.which", lambda exe: "C:\\Windows\\System32\\nvidia-smi.exe" if exe == "nvidia-smi" else None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout="NVIDIA GeForce RTX 3050, 6144 MiB\n",
            stderr="",
        ),
    )

    st = get_bubble_ai_status(cfg)
    assert st["models_ready"] is True
    assert st["device"] == "cpu"
    assert st["available"] is False
    assert any(m.startswith("torch>=2.3.0") for m in st["missing_packages"])
    assert any(m.startswith("ultralytics>=8.3.78") for m in st["missing_packages"])
    assert st["gpu_name"] == "NVIDIA GeForce RTX 3050"
    assert st["vram_gb"] == pytest.approx(6.0, abs=0.05)
    assert (
        'pip install -e ".[bubbles]" --extra-index-url https://download.pytorch.org/whl/cu126'
        in (st["cuda_warning"] or "")
    )


def test_folder_scan_skips_existing_in_missing_only_and_cancels_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cbz1 = tmp_path / "a.cbz"
    cbz2 = tmp_path / "b.cbz"
    _make_cbz(cbz1, 2)
    _make_cbz(cbz2, 4)

    backend = _FakeBackend()
    res1 = scan_cbz_path(tmp_path, backend=backend)  # default folder mode = missing_only
    assert res1["scanned_files"] == 2
    assert sidecar_path_for_cbz(cbz1).exists()
    assert load_bubble_map(sidecar_path_for_cbz(cbz1), expected_pages=2) is not None

    # Second folder scan skips both without touching backend or opening the CBZ archives
    def fail_zip_open(*args, **kwargs):
        raise AssertionError("missing_only must not open CBZ when valid sidecar exists")

    monkeypatch.setattr(zipfile, "ZipFile", fail_zip_open)
    prev_calls = backend.calls
    res2 = scan_cbz_path(tmp_path, backend=backend)
    assert res2["skipped_files"] == 2
    assert backend.calls == prev_calls
    monkeypatch.undo()

    # Mid-scan cancellation stops on page 2 and leaves no corrupt tmp or sidecar
    cbz3 = tmp_path / "c.cbz"
    _make_cbz(cbz3, 5)
    cancel_after = {"n": 0}

    def cancel_cb() -> bool:
        cancel_after["n"] += 1
        return cancel_after["n"] >= 2

    with pytest.raises(ScanCancelledError):
        scan_cbz_file(cbz3, backend=backend, cancel_cb=cancel_cb)
    assert not sidecar_path_for_cbz(cbz3).exists()
    assert not (tmp_path / "c.bubbles.json.tmp").exists()


def test_scan_chapter_bubbles_rescan_unedited_and_force(tmp_path: Path):
    chapter = tmp_path / "ch01"
    _make_chapter_folder(chapter, 3)

    edited_box = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2, "kind": "manual", "conf": 1.0}
    save_bubble_map_atomic(
        chapter / "bubbles.json",
        {
            "schema_version": 1,
            "engine": "mock-detector",
            "direction": "rtl",
            "source_pages": 3,
            "manually_edited": True,
            "updated_at": "2026-12-25T00:00:00+00:00",
            "pages": {
                "1": {"bubbles": [edited_box], "edited": True},
                "2": {"bubbles": [], "edited": False},
            },
        },
    )

    backend = _FakeBackend()
    res_missing = scan_chapter_bubbles(chapter, backend=backend, scan_mode="missing_only")
    assert res_missing["skipped"] is True
    assert backend.calls == 0

    res_unedited = scan_chapter_bubbles(chapter, backend=backend, scan_mode="rescan_unedited")
    assert res_unedited["scanned_pages"] == 2
    assert backend.calls == 2
    loaded = load_bubble_map(chapter / "bubbles.json", expected_pages=3)
    assert loaded is not None
    assert loaded["manually_edited"] is True
    assert loaded["pages"]["1"]["edited"] is True
    assert loaded["pages"]["1"]["bubbles"][0]["kind"] == "manual"
    assert loaded["pages"]["2"]["edited"] is False
    assert loaded["pages"]["3"]["edited"] is False

    res_force = scan_chapter_bubbles(chapter, backend=backend, scan_mode="force")
    assert res_force["scanned_pages"] == 3
    loaded_force = load_bubble_map(chapter / "bubbles.json", expected_pages=3)
    assert loaded_force is not None
    assert loaded_force["manually_edited"] is False
    assert loaded_force["pages"]["1"]["edited"] is False
    assert loaded_force["pages"]["1"]["bubbles"][0]["kind"] == "bubble"


def test_scan_cbz_path_file_defaults_to_rescan_unedited_and_validates_inputs(tmp_path: Path):
    cbz = tmp_path / "single.cbz"
    _make_cbz(cbz, 2)
    save_bubble_map_atomic(
        sidecar_path_for_cbz(cbz),
        {
            "schema_version": 1,
            "engine": "mock-detector",
            "direction": "rtl",
            "source_pages": 2,
            "manually_edited": True,
            "updated_at": "2026-12-25T00:00:00+00:00",
            "pages": {
                "1": {
                    "bubbles": [{"x": 0.2, "y": 0.2, "w": 0.2, "h": 0.2, "kind": "manual", "conf": 1.0}],
                    "edited": True,
                }
            },
        },
    )
    backend = _FakeBackend()
    res = scan_cbz_path(cbz, backend=backend)
    assert res["scan_mode"] == "rescan_unedited"
    assert res["scanned_files"] == 1
    assert backend.calls == 1
    loaded = load_bubble_map(sidecar_path_for_cbz(cbz), expected_pages=2)
    assert loaded is not None
    assert loaded["pages"]["1"]["edited"] is True
    assert loaded["pages"]["2"]["edited"] is False

    with pytest.raises(ValueError, match="scan_mode"):
        scan_cbz_path(cbz, backend=backend, scan_mode="invalid")

    with pytest.raises(FileNotFoundError):
        scan_cbz_path(tmp_path / "does-not-exist.cbz", backend=backend)


def test_gpu_lock_serializes_concurrent_scans(tmp_path: Path):
    cbz1 = tmp_path / "t1.cbz"
    cbz2 = tmp_path / "t2.cbz"
    _make_cbz(cbz1, 2)
    _make_cbz(cbz2, 2)
    backend = _FakeBackend(delay=0.03)
    errors: list[Exception] = []

    def worker(p: Path):
        try:
            scan_cbz_file(p, backend=backend)
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=(cbz1,))
    t2 = threading.Thread(target=worker, args=(cbz2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert not errors
    assert backend.max_concurrent == 1


def test_detect_page_bubbles_orders_rtl_and_acquires_gpu_lock():
    img = Image.new("RGB", (400, 600), (255, 255, 255))
    backend = _FakeBackend(
        boxes=[
            {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2, "kind": "bubble", "conf": 0.9},
            {"x": 0.7, "y": 0.1, "w": 0.2, "h": 0.2, "kind": "bubble", "conf": 0.9},
            {"x": 0.5, "y": 0.5, "w": 0.2, "h": 0.1, "kind": "bubble", "conf": 0.1},  # below threshold
        ],
        panels=[(0.0, 0.0, 1.0, 1.0)],
    )
    page = detect_page_bubbles(img, backend=backend, direction="rtl", conf_threshold=0.35)
    assert page["edited"] is False
    assert len(page["bubbles"]) == 2
    assert page["bubbles"][0]["x"] > page["bubbles"][1]["x"]

    # Confirm GPU_LOCK blocks a worker thread during detect_page_bubbles
    entered = threading.Event()
    done = threading.Event()

    def run_detect():
        entered.set()
        detect_page_bubbles(img, backend=backend)
        done.set()

    with GPU_LOCK:
        t = threading.Thread(target=run_detect)
        t.start()
        assert entered.wait(timeout=1.0)
        assert not done.wait(timeout=0.05)
    t.join(timeout=2.0)
    assert done.is_set()


def test_rtdetr_yolo_backend_fallback_to_classic_panels_and_no_deadlock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    rtdetr_dir = cfg.models_dir / "rtdetr-v2"
    panels_dir = cfg.models_dir / "panels"
    rtdetr_dir.mkdir(parents=True)
    panels_dir.mkdir(parents=True)
    (rtdetr_dir / "config.json").write_text("{}", encoding="utf-8")
    (rtdetr_dir / "model.safetensors").write_bytes(b"weights")
    (panels_dir / PANEL_MODEL_FILENAME).write_bytes(b"pt")

    # Build a synthetic 2-panel manga image separated by a horizontal white gutter
    img = Image.new("RGB", (400, 600), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((20, 20, 380, 270), fill=(40, 40, 40))
    draw.rectangle((20, 330, 380, 580), fill=(40, 40, 40))

    class _FakeArray:
        def __init__(self, data):
            self._data = data

        def tolist(self):
            return self._data

    class _FakeTensor:
        device = "cpu"

        def to(self, device):
            return self

    class _FakeInferenceMode:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_torch = types.ModuleType("torch")
    fake_torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    fake_torch.float16 = "float16"
    fake_torch.inference_mode = _FakeInferenceMode
    fake_torch.tensor = lambda data, device=None: _FakeTensor()

    class _FakeProcessor:
        @classmethod
        def from_pretrained(cls, source, **kwargs):
            assert source == str(rtdetr_dir)
            return cls()

        def __call__(self, images, return_tensors="pt"):
            return {"pixel_values": _FakeTensor()}

        def post_process_object_detection(self, outputs, threshold, target_sizes):
            return [
                {
                    "boxes": _FakeArray([[240.0, 40.0, 360.0, 140.0], [40.0, 360.0, 160.0, 460.0]]),
                    "scores": _FakeArray([0.92, 0.88]),
                    "labels": _FakeArray([0, 0]),
                }
            ]

    class _FakeModel:
        config = types.SimpleNamespace(id2label={0: "bubble", 1: "text_bubble", 2: "text_free"})

        @classmethod
        def from_pretrained(cls, source, **kwargs):
            return cls()

        def to(self, device):
            return self

        def eval(self):
            return self

        def __call__(self, **inputs):
            return types.SimpleNamespace(logits=_FakeTensor())

    fake_transformers = types.ModuleType("transformers")
    fake_transformers.AutoImageProcessor = _FakeProcessor
    fake_transformers.AutoModelForObjectDetection = _FakeModel

    class _FakeYOLO:
        def __init__(self, weights_path: str):
            assert weights_path == str(panels_dir / PANEL_MODEL_FILENAME)

        def predict(self, source, verbose=False, device="cpu"):
            # Only 1 panel returned, forcing fallback to classic panel detector
            boxes = types.SimpleNamespace(xyxy=_FakeArray([[0.0, 0.0, 400.0, 600.0]]))
            return [types.SimpleNamespace(boxes=boxes)]

    fake_ultralytics = types.ModuleType("ultralytics")
    fake_ultralytics.YOLO = _FakeYOLO

    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)
    monkeypatch.setitem(sys.modules, "ultralytics", fake_ultralytics)

    backend = RtDetrYoloBackend(cfg)
    raw_boxes, panels = backend.detect(img)
    assert len(raw_boxes) == 2
    assert raw_boxes[0]["x"] == pytest.approx(0.6)
    assert raw_boxes[0]["w"] == pytest.approx(0.3)
    assert len(panels) >= 2
    assert all(isinstance(p, tuple) and len(p) == 4 for p in panels)

    # Verify calling through detect_page_bubbles does not deadlock on GPU_LOCK
    page = detect_page_bubbles(img, backend=backend, direction="rtl")
    assert len(page["bubbles"]) == 2
    assert page["bubbles"][0]["x"] > page["bubbles"][1]["x"]


def test_download_bubble_models_uses_expected_repos_and_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    calls: list[tuple[str, dict]] = []
    progress: list[tuple[int, int, str]] = []

    fake_hf = types.ModuleType("huggingface_hub")

    def fake_snapshot_download(**kwargs):
        calls.append(("snapshot_download", kwargs))
        return kwargs["local_dir"]

    def fake_hf_hub_download(**kwargs):
        calls.append(("hf_hub_download", kwargs))
        return str(Path(kwargs["local_dir"]) / kwargs["filename"])

    fake_hf.snapshot_download = fake_snapshot_download
    fake_hf.hf_hub_download = fake_hf_hub_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)

    res = download_bubble_models(cfg, progress_cb=lambda cur, tot, msg: progress.append((cur, tot, msg)))
    assert res["models_ready"] is True
    assert calls[0][0] == "snapshot_download"
    assert calls[0][1]["repo_id"] == BUBBLE_MODEL_ID
    assert calls[0][1]["local_dir"] == str(cfg.models_dir / "rtdetr-v2")
    assert calls[1][0] == "hf_hub_download"
    assert calls[1][1]["repo_id"] == PANEL_MODEL_REPO
    assert calls[1][1]["filename"] == PANEL_MODEL_FILENAME
    assert calls[1][1]["local_dir"] == str(cfg.models_dir / "panels")
    assert len(progress) == 3


def test_status_falls_back_without_packaging_installed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    versions = {
        "torch": "2.2.0",
        "torchvision": "0.18.0+cu126",
        "transformers": "4.49.0rc1",
        "ultralytics": "8.3.78.post1",
        "huggingface-hub": "0.24",
        "safetensors": "bad-ver",
    }

    monkeypatch.setitem(sys.modules, "packaging", None)
    monkeypatch.setitem(sys.modules, "packaging.version", None)
    monkeypatch.setattr(importlib.metadata, "version", lambda name: versions[name])

    st = get_bubble_ai_status(cfg)
    assert any(m.startswith("torch>=2.3.0") for m in st["missing_packages"])
    assert any(m.startswith("transformers>=4.49.0") for m in st["missing_packages"])
    assert any(m.startswith("safetensors>=0.4.3") for m in st["missing_packages"])
    assert not any(m.startswith("torchvision") for m in st["missing_packages"])
    assert not any(m.startswith("ultralytics") for m in st["missing_packages"])
    assert not any(m.startswith("huggingface-hub") for m in st["missing_packages"])


def test_partial_download_rejected_by_status_and_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data")
    rtdetr_dir = cfg.models_dir / "rtdetr-v2"
    panels_dir = cfg.models_dir / "panels"
    rtdetr_dir.mkdir(parents=True)
    panels_dir.mkdir(parents=True)
    # Interrupted download: config.json without weights + 0-byte best.pt
    (rtdetr_dir / "config.json").write_text("{}", encoding="utf-8")
    (panels_dir / PANEL_MODEL_FILENAME).write_bytes(b"")

    assert get_bubble_ai_status(cfg)["models_ready"] is False

    seen_sources: list[tuple[str, dict]] = []

    class _FakeArray:
        def __init__(self, data):
            self._data = data

        def tolist(self):
            return self._data

    class _FakeTensor:
        device = "cpu"

        def to(self, device):
            return self

    class _FakeInferenceMode:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_torch = types.ModuleType("torch")
    fake_torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    fake_torch.float16 = "float16"
    fake_torch.inference_mode = _FakeInferenceMode
    fake_torch.tensor = lambda data, device=None: _FakeTensor()

    class _FakeProcessor:
        @classmethod
        def from_pretrained(cls, source, **kwargs):
            seen_sources.append((source, kwargs))
            return cls()

        def __call__(self, images, return_tensors="pt"):
            return {"pixel_values": _FakeTensor()}

        def post_process_object_detection(self, outputs, threshold, target_sizes):
            return [{"boxes": _FakeArray([]), "scores": _FakeArray([]), "labels": _FakeArray([])}]

    class _FakeModel:
        config = types.SimpleNamespace(id2label={0: "bubble"})

        @classmethod
        def from_pretrained(cls, source, **kwargs):
            return cls()

        def to(self, device):
            return self

        def eval(self):
            return self

        def __call__(self, **inputs):
            return types.SimpleNamespace(logits=_FakeTensor())

    fake_transformers = types.ModuleType("transformers")
    fake_transformers.AutoImageProcessor = _FakeProcessor
    fake_transformers.AutoModelForObjectDetection = _FakeModel

    class _FakeYOLO:
        def __init__(self, weights_path: str):
            self.weights_path = weights_path

        def predict(self, source, verbose=False, device="cpu"):
            return [types.SimpleNamespace(boxes=None)]

    fake_ultralytics = types.ModuleType("ultralytics")
    fake_ultralytics.YOLO = _FakeYOLO

    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)
    monkeypatch.setitem(sys.modules, "ultralytics", fake_ultralytics)

    img = Image.new("RGB", (200, 300), (255, 255, 255))
    backend = RtDetrYoloBackend(cfg)
    with pytest.raises(FileNotFoundError, match="Panel detector weights not found"):
        backend.detect(img)
    assert seen_sources == []

    # Once best.pt is non-empty, incomplete rtdetr-v2/ (even with 0-byte weights) falls back to HF ID.
    (rtdetr_dir / "model.safetensors").write_bytes(b"")
    (panels_dir / PANEL_MODEL_FILENAME).write_bytes(b"pt")
    assert get_bubble_ai_status(cfg)["models_ready"] is False
    backend.detect(img)
    assert seen_sources == [
        (BUBBLE_MODEL_ID, {"cache_dir": str(cfg.models_dir / "hf_cache")})
    ]


def _make_textured_bordered_page(
    path: Path,
    width: int = 600,
    height: int = 800,
    border: int = 100,
    seed: int = 1,
) -> Path:
    import random

    rng = random.Random(seed)
    img = Image.new("RGB", (width, height), (255, 255, 255))
    inner_w = width - 2 * border
    inner_h = height - 2 * border
    raw = bytes(rng.randrange(10, 220) for _ in range(inner_w * inner_h * 3))
    patch = Image.frombytes("RGB", (inner_w, inner_h), raw)
    img.paste(patch, (border, border))
    img.save(path, format="PNG")
    return path


def test_converter_embeds_reprojected_bubbles_with_cover_blank_and_multipart_split(
    tmp_path: Path,
):
    from komahub.db import Database
    from komahub.models import ConvertRequest, DevicePresetId, OutputFormat
    from komahub.services.converter import convert_and_export
    from komahub.services.importer import import_local_path

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    cfg.ensure_directories()
    db = Database(cfg.db_path)

    src_dir = tmp_path / "MangaSrc" / "Cap 01"
    src_dir.mkdir(parents=True)
    _make_textured_bordered_page(src_dir / "0001.png", width=600, height=800, border=100, seed=11)
    Image.new("RGB", (600, 800), (255, 255, 255)).save(src_dir / "0002.png", format="PNG")  # blank
    _make_textured_bordered_page(src_dir / "0003.png", width=600, height=800, border=100, seed=22)
    _make_textured_bordered_page(src_dir / "0004.png", width=600, height=800, border=100, seed=33)

    imported = import_local_path(cfg, db, str(src_dir.parent), series_title="SplitManga")
    series = imported["series"]
    chapter = imported["chapters"][0]
    chap_folder = Path(chapter["folder_path"])

    cover_path = tmp_path / "vol1_cover.png"
    _make_textured_bordered_page(cover_path, width=400, height=600, border=0, seed=99)
    db.set_volume_cover(int(series["id"]), "01", str(cover_path))

    # Manual edited bubble on page 1 inside the content region (border is ~100px => 0.167..0.833 x, 0.125..0.875 y)
    manual_box = {"x": 0.30, "y": 0.30, "w": 0.20, "h": 0.20, "kind": "manual", "conf": 1.0}
    save_bubble_map_atomic(
        chap_folder / "bubbles.json",
        {
            "schema_version": 1,
            "engine": "manual-editor",
            "direction": "rtl",
            "source_pages": 4,
            "manually_edited": True,
            "updated_at": "2026-12-25T00:00:00+00:00",
            "pages": {
                "1": {"bubbles": [manual_box], "edited": True},
                "3": {
                    "bubbles": [{"x": 0.40, "y": 0.25, "w": 0.18, "h": 0.15, "kind": "bubble", "conf": 0.9}],
                    "edited": False,
                },
                "4": {
                    "bubbles": [{"x": 0.25, "y": 0.40, "w": 0.22, "h": 0.18, "kind": "bubble", "conf": 0.85}],
                    "edited": True,
                },
            },
        },
    )

    # First measure single-export total size with no split so max_size_mb reliably forces 2 parts
    unsplit = convert_and_export(
        cfg,
        db,
        ConvertRequest(
            series_id=int(series["id"]),
            chapter_ids=[int(chapter["id"])],
            output_format=OutputFormat.CBZ,
            preset_id=DevicePresetId.KOREADER.value,
            volume="01",
            auto_crop=True,
            remove_blank_pages=True,
            generate_bubbles=True,
        ),
        bubble_backend=_FakeBackend(),
    )
    assert unsplit["page_count"] == 4  # FrontCover + 3 non-blank pages
    half_mb = (unsplit["file_size"] * 0.62) / (1024 * 1024)

    backend = _FakeBackend()
    primary = convert_and_export(
        cfg,
        db,
        ConvertRequest(
            series_id=int(series["id"]),
            chapter_ids=[int(chapter["id"])],
            output_format=OutputFormat.CBZ,
            preset_id=DevicePresetId.KOREADER.value,
            volume="01",
            auto_crop=True,
            remove_blank_pages=True,
            generate_bubbles=True,
            max_size_mb=half_mb,
        ),
        bubble_backend=backend,
    )
    part_ids = primary["part_export_ids"]
    assert len(part_ids) == 2
    assert backend.calls == 0  # all non-blank pages already had projectable bubbles

    exp1 = db.get_export(part_ids[0])
    exp2 = db.get_export(part_ids[1])
    assert exp1 is not None and exp2 is not None

    import json

    with zipfile.ZipFile(exp1["file_path"], "r") as zf1:
        assert "KomaBubbles.json" in zf1.namelist()
        b1 = json.loads(zf1.read("KomaBubbles.json").decode("utf-8"))
        part1_img_count = sum(1 for n in zf1.namelist() if n.endswith((".webp", ".png", ".jpg")))
    assert b1["source_pages"] == part1_img_count
    assert "1" not in b1["pages"] or not b1["pages"]["1"]["bubbles"]
    assert b1["pages"]["2"]["edited"] is True
    proj_box = b1["pages"]["2"]["bubbles"][0]
    assert proj_box["kind"] == "manual"
    # Auto-crop trims the white border, so normalized box width grows significantly from 0.20
    assert proj_box["w"] > 0.25

    with zipfile.ZipFile(exp2["file_path"], "r") as zf2:
        assert "KomaBubbles.json" in zf2.namelist()
        b2 = json.loads(zf2.read("KomaBubbles.json").decode("utf-8"))
        part2_img_count = sum(1 for n in zf2.namelist() if n.endswith((".webp", ".png", ".jpg")))
    assert b2["source_pages"] == part2_img_count
    assert "1" in b2["pages"]
    assert len(b2["pages"]["1"]["bubbles"]) == 1


def test_converter_inherits_user_preferences_and_forwards_from_volumes_and_watcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import json

    from fastapi.testclient import TestClient

    from komahub.main import create_app
    from komahub.models import (
        BatchVolumeRequest,
        ConvertRequest,
        KoreaderPluginInstallRequest,
        PluginInstallRequest,
        VolumeExportRequest,
        WatchAutomationConfig,
    )
    from komahub.services import auto_watcher as auto_watcher_mod
    from komahub.services import converter as converter_mod
    from komahub.services import jobs as jobs_mod
    from komahub.services.importer import import_local_path

    assert KoreaderPluginInstallRequest is not PluginInstallRequest

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        db = app.state.db
        jobs = app.state.jobs

        # Enable bubbles globally via PUT /api/settings
        r_set = client.put(
            "/api/settings",
            json={
                "generate_bubbles_on_export": True,
                "bubble_default_confidence": 0.55,
                "bubble_include_free_text": True,
            },
        )
        assert r_set.status_code == 200
        assert r_set.json()["generate_bubbles_on_export"] is True
        assert r_set.json()["bubble_default_confidence"] == pytest.approx(0.55)
        assert r_set.json()["bubble_include_free_text"] is True

        src_dir = tmp_path / "PrefManga" / "Cap 01"
        src_dir.mkdir(parents=True)
        _make_chapter_folder(src_dir, 2)
        imported = import_local_path(cfg, db, str(src_dir.parent), series_title="PrefManga")
        sid = int(imported["series"]["id"])
        cid = int(imported["chapters"][0]["id"])
        db.update_chapter(cid, volume="01")

        backend = _FakeBackend(
            boxes=[
                {"x": 0.5, "y": 0.1, "w": 0.2, "h": 0.2, "kind": "bubble", "conf": 0.45},  # filtered by inherited 0.55
                {"x": 0.2, "y": 0.2, "w": 0.2, "h": 0.2, "kind": "text_free", "conf": 0.80},  # kept by inherited include_free_text=True
            ]
        )
        exp = converter_mod.convert_and_export(
            cfg,
            db,
            ConvertRequest(series_id=sid, chapter_ids=[cid], auto_crop=False),
            bubble_backend=backend,
        )
        assert backend.calls == 2
        with zipfile.ZipFile(exp["file_path"], "r") as zf:
            assert "KomaBubbles.json" in zf.namelist()
            bmap = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
        assert len(bmap["pages"]["1"]["bubbles"]) == 1
        assert bmap["pages"]["1"]["bubbles"][0]["kind"] == "text_free"

        # DB helper update_export_file_meta
        updated_exp = db.update_export_file_meta(int(exp["id"]), 12345, "abc123hash")
        assert updated_exp is not None
        assert updated_exp["file_size"] == 12345
        assert updated_exp["kosync_hash"] == "abc123hash"
        assert db.update_export_file_meta(999999, 1, "x") is None

        # Verify forwarding from volumes routes, batch volumes, and auto_watcher
        captured: list[ConvertRequest] = []
        orig_submit = jobs.submit_convert

        def spy_submit(req: ConvertRequest):
            captured.append(req)
            return jobs._create_job("convert", "spy")[0]

        monkeypatch.setattr(jobs, "submit_convert", spy_submit)
        r_single = client.post(
            f"/api/series/{sid}/volumes/01/export",
            json={"generate_bubbles": True, "bubble_confidence": 0.62, "include_free_text": True},
        )
        assert r_single.status_code == 202
        r_all = client.post(
            f"/api/series/{sid}/volumes/export-all",
            json={"generate_bubbles": False, "bubble_confidence": 0.42, "include_free_text": False},
        )
        assert r_all.status_code == 202
        assert (captured[0].generate_bubbles, captured[0].bubble_confidence, captured[0].include_free_text) == (
            True,
            0.62,
            True,
        )
        assert (captured[1].generate_bubbles, captured[1].bubble_confidence, captured[1].include_free_text) == (
            False,
            0.42,
            False,
        )
        monkeypatch.setattr(jobs, "submit_convert", orig_submit)

        batch_captured: list[ConvertRequest] = []

        def fake_convert(settings_, db_, req_, progress_cb=None):
            batch_captured.append(req_)
            return {"id": 1, "part_export_ids": [1]}

        monkeypatch.setattr(jobs_mod, "convert_and_export", fake_convert)
        b_job = jobs.submit_batch_volumes(
            BatchVolumeRequest(
                series_id=sid,
                chapters_per_volume=1,
                generate_bubbles=True,
                bubble_confidence=0.71,
                include_free_text=True,
            )
        )
        for _ in range(100):
            cur = jobs.get_job(b_job.id)
            if cur and cur.status in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.02)
        assert len(batch_captured) == 1
        assert (
            batch_captured[0].generate_bubbles,
            batch_captured[0].bubble_confidence,
            batch_captured[0].include_free_text,
        ) == (True, 0.71, True)

        watcher_captured: list[ConvertRequest] = []
        watch_dir = tmp_path / "watch_in"
        watch_dir.mkdir()
        _make_cbz(watch_dir / "AutoBook - Cap 01.cbz", n_pages=1)
        monkeypatch.setattr(
            auto_watcher_mod,
            "convert_and_export",
            lambda settings_, db_, req_: (watcher_captured.append(req_), {"id": 1, "part_export_ids": [1]})[1],
        )
        aw = auto_watcher_mod.AutoWatchService(cfg, db, jobs)
        aw.save_config(
            WatchAutomationConfig(
                enabled=False,
                folder_path=str(watch_dir),
                auto_convert=True,
                generate_bubbles=True,
                bubble_confidence=0.48,
                include_free_text=True,
            )
        )
        aw.run_once(sync_convert=True)
        assert len(watcher_captured) == 1
        assert (
            watcher_captured[0].generate_bubbles,
            watcher_captured[0].bubble_confidence,
            watcher_captured[0].include_free_text,
        ) == (True, 0.48, True)


def test_opds_embeds_existing_bubbles_and_invalidates_on_edit_and_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import json

    from fastapi.testclient import TestClient

    from komahub.main import create_app
    from komahub.services import bubbles as bubbles_mod
    from komahub.services.importer import import_local_path

    def forbid_ai(*args, **kwargs):
        raise AssertionError("OPDS must never invoke AI detection during HTTP GET")

    monkeypatch.setattr(bubbles_mod, "get_default_backend", forbid_ai)
    monkeypatch.setattr(bubbles_mod, "detect_page_bubbles", forbid_ai)

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        db = app.state.db
        src_dir = tmp_path / "OpdsManga" / "Cap 01"
        src_dir.mkdir(parents=True)
        _make_textured_bordered_page(src_dir / "0001.png", width=600, height=800, border=100, seed=7)
        _make_textured_bordered_page(src_dir / "0002.png", width=600, height=800, border=100, seed=8)
        imported = import_local_path(cfg, db, str(src_dir.parent), series_title="OpdsManga")
        chapter = imported["chapters"][0]
        cid = int(chapter["id"])
        bpath = Path(chapter["folder_path"]) / "bubbles.json"

        save_bubble_map_atomic(
            bpath,
            {
                "schema_version": 1,
                "engine": "manual-editor",
                "direction": "rtl",
                "source_pages": 2,
                "manually_edited": True,
                "updated_at": "2026-12-25T00:00:00+00:00",
                "pages": {
                    "1": {
                        "bubbles": [{"x": 0.30, "y": 0.30, "w": 0.20, "h": 0.20, "kind": "manual", "conf": 1.0}],
                        "edited": True,
                    }
                },
            },
        )

        # Raw OPDS chapter download includes KomaBubbles.json
        r_raw = client.get(f"/opds/download/chapter/{cid}")
        assert r_raw.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_raw.content), "r") as zf:
            assert "KomaBubbles.json" in zf.namelist()
            raw_b = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
        assert raw_b["pages"]["1"]["bubbles"][0]["x"] == pytest.approx(0.30)

        # Preset OPDS chapter download embeds reprojected KomaBubbles.json + creates .stamp.json
        r_pre1 = client.get(f"/opds/preset/koreader/download/chapter/{cid}")
        assert r_pre1.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_pre1.content), "r") as zf:
            assert "KomaBubbles.json" in zf.namelist()
            pre1_b = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
        assert pre1_b["pages"]["1"]["edited"] is True
        assert pre1_b["pages"]["1"]["bubbles"][0]["w"] > 0.25

        stamp_path = cfg.opds_cache_dir / "koreader" / f"ch_{cid}.cbz.stamp.json"
        assert stamp_path.is_file()
        stamp_data = json.loads(stamp_path.read_text(encoding="utf-8"))
        assert set(stamp_data.keys()) >= {
            "preset_hash",
            "image_count",
            "max_img_mtime_ns",
            "bubbles_exists",
            "bubbles_mtime_ns",
            "bubbles_size",
        }

        # Edit bubbles.json (even rapidly within the same filesystem tick) -> cache invalidated
        save_bubble_map_atomic(
            bpath,
            {
                "schema_version": 1,
                "engine": "manual-editor",
                "direction": "rtl",
                "source_pages": 2,
                "manually_edited": True,
                "updated_at": "2026-12-25T00:00:01+00:00",
                "pages": {
                    "1": {
                        "bubbles": [
                            {"x": 0.40, "y": 0.40, "w": 0.20, "h": 0.20, "kind": "manual", "conf": 1.0},
                            {"x": 0.60, "y": 0.60, "w": 0.10, "h": 0.10, "kind": "manual", "conf": 1.0},
                        ],
                        "edited": True,
                    }
                },
            },
        )
        r_pre2 = client.get(f"/opds/preset/koreader/download/chapter/{cid}")
        assert r_pre2.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_pre2.content), "r") as zf:
            pre2_b = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
        assert len(pre2_b["pages"]["1"]["bubbles"]) == 2

        # Delete bubbles.json -> cache invalidated and KomaBubbles.json removed
        bpath.unlink()
        r_pre3 = client.get(f"/opds/preset/koreader/download/chapter/{cid}")
        assert r_pre3.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_pre3.content), "r") as zf:
            assert "KomaBubbles.json" not in zf.namelist()


def test_usb_copy_copies_sidecar_and_delete_export_cleans_sidecar(tmp_path: Path):
    from fastapi.testclient import TestClient

    from komahub.main import create_app
    from komahub.models import ConvertRequest, OutputFormat
    from komahub.services.converter import convert_and_export
    from komahub.services.importer import import_local_path
    from komahub.services.watcher import copy_exports_to_destination

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        db = app.state.db
        src_dir = tmp_path / "UsbManga" / "Cap 01"
        src_dir.mkdir(parents=True)
        _make_chapter_folder(src_dir, 2)
        imported = import_local_path(cfg, db, str(src_dir.parent), series_title="UsbManga")
        exp = convert_and_export(
            cfg,
            db,
            ConvertRequest(
                series_id=int(imported["series"]["id"]),
                chapter_ids=[int(imported["chapters"][0]["id"])],
                output_format=OutputFormat.CBZ,
            ),
        )
        cbz_path = Path(exp["file_path"])
        sidecar = sidecar_path_for_cbz(cbz_path)
        save_bubble_map_atomic(
            sidecar,
            {
                "schema_version": 1,
                "engine": "mock",
                "direction": "rtl",
                "source_pages": 2,
                "manually_edited": False,
                "updated_at": "2026-12-25T00:00:00+00:00",
                "pages": {},
            },
        )

        usb_dest = tmp_path / "koreader_usb"
        res = copy_exports_to_destination(db, [int(exp["id"])], usb_dest)
        copied_cbz = Path(res["files"][0]["destination"])
        copied_sidecar = sidecar_path_for_cbz(copied_cbz)
        assert copied_cbz.is_file()
        assert copied_sidecar.is_file()
        assert copied_sidecar.read_bytes() == sidecar.read_bytes()

        r_del = client.delete(f"/api/exports/{exp['id']}")
        assert r_del.status_code == 200
        assert not cbz_path.exists()
        assert not sidecar.exists()


def test_job_manager_cancel_bubble_scan_sets_status_cancelled(tmp_path: Path):
    from komahub.db import Database
    from komahub.models import BubbleScanRequest
    from komahub.services.jobs import JobManager

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    cfg.ensure_directories()
    db = Database(cfg.db_path)
    jobs = JobManager(cfg, db, max_workers=1)

    cbz_path = tmp_path / "slow.cbz"
    _make_cbz(cbz_path, n_pages=6)

    started = threading.Event()

    class _SlowBackend:
        engine_name = "slow-mock"

        def detect(self, image: Image.Image):
            started.set()
            time.sleep(0.08)
            return ([{"x": 0.2, "y": 0.2, "w": 0.2, "h": 0.2, "kind": "bubble", "conf": 0.9}], [])

    job = jobs.submit_bubble_scan_cbz(
        cbz_path,
        BubbleScanRequest(scan_mode="force"),
        backend=_SlowBackend(),
    )
    assert started.wait(timeout=2.0)
    cancelled = jobs.cancel_job(job.id)
    assert cancelled is not None
    assert cancelled.status == "cancelled"

    jobs._executor.shutdown(wait=True)
    final_job = jobs.get_job(job.id)
    assert final_job is not None
    assert final_job.status == "cancelled"
    assert not sidecar_path_for_cbz(cbz_path).exists()
    assert not (tmp_path / "slow.bubbles.json.tmp").exists()


def test_job_manager_bubble_model_download_and_chapter_scan_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from komahub.db import Database
    from komahub.models import BubbleScanRequest
    from komahub.services.importer import import_local_path
    from komahub.services.jobs import JobManager

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    cfg.ensure_directories()
    db = Database(cfg.db_path)
    jobs = JobManager(cfg, db, max_workers=1)

    fake_hf = types.ModuleType("huggingface_hub")
    fake_hf.snapshot_download = lambda **kwargs: kwargs["local_dir"]
    fake_hf.hf_hub_download = lambda **kwargs: str(Path(kwargs["local_dir"]) / kwargs["filename"])
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)

    dl_job = jobs.submit_bubble_model_download()

    src_dir = tmp_path / "JobCh" / "Cap 01"
    src_dir.mkdir(parents=True)
    _make_chapter_folder(src_dir, 2)
    imported = import_local_path(cfg, db, str(src_dir.parent), series_title="JobCh")
    chap = imported["chapters"][0]
    scan_job = jobs.submit_bubble_scan_chapter(
        int(chap["id"]),
        BubbleScanRequest(scan_mode="force"),
        backend=_FakeBackend(),
    )

    jobs._executor.shutdown(wait=True)
    final_dl = jobs.get_job(dl_job.id)
    final_scan = jobs.get_job(scan_job.id)
    assert final_dl is not None and final_dl.status == "completed"
    assert final_scan is not None and final_scan.status == "completed"
    assert (Path(chap["folder_path"]) / "bubbles.json").is_file()

