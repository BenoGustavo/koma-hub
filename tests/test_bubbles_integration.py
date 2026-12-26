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
