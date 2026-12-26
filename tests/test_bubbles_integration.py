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
    import os

    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else src_dir
    script = (
        "import sys\n"
        "import komahub.main\n"
        "import komahub.cli\n"
        "import komahub.services.bubbles\n"
        "import komahub.services.bubbles_core\n"
        "import komahub.services.cbz_loader\n"
        "heavy = ('torch', 'torchvision', 'transformers', 'ultralytics', 'huggingface_hub', 'safetensors')\n"
        "loaded = [m for m in heavy if m in sys.modules]\n"
        "assert not loaded, f'Heavy AI packages imported eagerly: {loaded}'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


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
    assert page["w"] == 400
    assert page["h"] == 600
    assert page["spread"] is False
    assert page["edited"] is False
    assert len(page["bubbles"]) == 2
    assert page["bubbles"][0]["x"] > page["bubbles"][1]["x"]

    spread_img = Image.new("RGB", (800, 600), (255, 255, 255))
    spread_page = detect_page_bubbles(spread_img, backend=backend, direction="rtl", conf_threshold=0.35)
    assert spread_page["w"] == 800
    assert spread_page["h"] == 600
    assert spread_page["spread"] is True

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
        part1_imgs = sorted(n for n in zf1.namelist() if n.endswith((".webp", ".png", ".jpg")))
        part1_img_count = len(part1_imgs)
        with Image.open(io.BytesIO(zf1.read(part1_imgs[1]))) as p2_img:
            p2_w, p2_h = p2_img.size
    assert b1["source_pages"] == part1_img_count
    assert "1" not in b1["pages"] or not b1["pages"]["1"]["bubbles"]
    assert b1["pages"]["2"]["edited"] is True
    assert b1["pages"]["2"]["w"] == p2_w
    assert b1["pages"]["2"]["h"] == p2_h
    assert b1["pages"]["2"]["spread"] is ((p2_w / max(1, p2_h)) >= 1.25)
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
            pre1_imgs = sorted(n for n in zf.namelist() if n.endswith((".webp", ".png", ".jpg")))
            with Image.open(io.BytesIO(zf.read(pre1_imgs[0]))) as pre_p1_img:
                pre_p1_w, pre_p1_h = pre_p1_img.size
        assert pre1_b["pages"]["1"]["edited"] is True
        assert pre1_b["pages"]["1"]["w"] == pre_p1_w
        assert pre1_b["pages"]["1"]["h"] == pre_p1_h
        assert pre1_b["pages"]["1"]["spread"] is ((pre_p1_w / max(1, pre_p1_h)) >= 1.25)
        assert pre1_b["pages"]["1"]["bubbles"][0]["w"] > 0.25

        stamp_path = cfg.opds_cache_dir / "koreader" / f"ch_{cid}.cbz.stamp.json"
        assert stamp_path.is_file()
        stamp_data = json.loads(stamp_path.read_text(encoding="utf-8"))
        assert set(stamp_data.keys()) >= {
            "preset_hash",
            "reading_direction",
            "image_count",
            "max_img_mtime_ns",
            "bubbles_exists",
            "bubbles_mtime_ns",
            "bubbles_size",
        }
        assert stamp_data["reading_direction"] == "rtl"

        # Flipping reading_direction invalidates OPDS cache
        db.update_series(int(chapter["series_id"]), reading_direction="ltr")
        r_pre_ltr = client.get(f"/opds/preset/koreader/download/chapter/{cid}")
        assert r_pre_ltr.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_pre_ltr.content), "r") as zf:
            pre_ltr_b = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
        assert pre_ltr_b["direction"] == "ltr"
        assert json.loads(stamp_path.read_text(encoding="utf-8"))["reading_direction"] == "ltr"
        db.update_series(int(chapter["series_id"]), reading_direction="rtl")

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


def _create_stub_koreader_plugin(project_root: Path) -> Path:
    plugin_dir = project_root / "koreader-plugin" / "komabubbles.koplugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "_meta.lua").write_text('return { name = "komabubbles" }\n', encoding="utf-8")
    (plugin_dir / "main.lua").write_text("return {}\n", encoding="utf-8")
    return plugin_dir


def test_path_guard_rejects_unc_and_restricts_lan_clients(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from fastapi.testclient import TestClient

    from komahub.main import create_app

    _create_stub_koreader_plugin(tmp_path)
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)

    outside_cbz = tmp_path / "outside.cbz"
    _make_cbz(outside_cbz, 2)

    usb_root = tmp_path / "kindle_usb"
    usb_books = usb_root / "books"
    usb_books.mkdir(parents=True)
    allowed_cbz = usb_books / "allowed.cbz"
    _make_cbz(allowed_cbz, 2)

    orig_exists = Path.exists
    orig_resolve = Path.resolve

    def guarded_exists(self: Path) -> bool:
        s = str(self)
        if s.replace("\\", "/").startswith("//"):
            raise AssertionError(f"Path.exists must not be called on UNC path: {s}")
        return orig_exists(self)

    def guarded_resolve(self: Path, strict: bool = False) -> Path:
        s = str(self)
        if s.replace("\\", "/").startswith("//"):
            raise AssertionError(f"Path.resolve must not be called on UNC path: {s}")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "exists", guarded_exists)
    monkeypatch.setattr(Path, "resolve", guarded_resolve)

    with TestClient(app) as local_client:
        app.state.db.create_export_target("Kindle USB", str(usb_root))

        # UNC paths (including mixed separators) blocked unconditionally before Path.exists/resolve
        for unc in (
            r"\\evil-server\share\x.cbz",
            "//evil-server/share/x.cbz",
            r"\/evil-server\share\x.cbz",
            r"/\evil-server/share/x.cbz",
        ):
            r_get = local_client.get("/api/bubbles/cbz", params={"path": unc})
            assert r_get.status_code in (400, 403)
            r_img = local_client.get("/api/bubbles/cbz/page-image", params={"path": unc, "page": 1})
            assert r_img.status_code in (400, 403)
            r_det = local_client.post("/api/bubbles/detect-page", json={"path": unc, "page": 1})
            assert r_det.status_code in (400, 403)
            r_list = local_client.get("/api/bubbles/cbz/list", params={"dir": unc})
            assert r_list.status_code in (400, 403)
            r_inst = local_client.post("/api/koreader/install-plugin", json={"target_dir": unc})
            assert r_inst.status_code in (400, 403)

        # Arbitrary non-plugin destination rejected even on loopback
        r_bad_plugin = local_client.post(
            "/api/koreader/install-plugin",
            json={"target_dir": r"C:\Windows\Temp"},
        )
        assert r_bad_plugin.status_code in (400, 403)

    with TestClient(app, client=("192.168.1.50", 50000)) as lan_client:
        # Outside exports_dir/watch_dir/export_targets -> 403
        assert lan_client.get("/api/bubbles/cbz", params={"path": str(outside_cbz)}).status_code == 403
        assert (
            lan_client.post(
                "/api/bubbles/detect-page",
                json={"path": str(outside_cbz), "page": 1},
            ).status_code
            == 403
        )
        assert (
            lan_client.post(
                "/api/bubbles/scan/cbz",
                json={"path": str(outside_cbz)},
            ).status_code
            == 403
        )

        # Inside registered export_target -> 200
        r_ok = lan_client.get("/api/bubbles/cbz", params={"path": str(allowed_cbz)})
        assert r_ok.status_code == 200

        # Non-loopback targeting parent of a registered USB target -> 403
        parent_of_usb = tmp_path / "koreader"
        usb_nested = parent_of_usb / "plugins"
        usb_nested.mkdir(parents=True)
        app.state.db.create_export_target("Kindle Nested Plugins", str(usb_nested))
        assert (
            lan_client.post(
                "/api/koreader/install-plugin",
                json={"target_dir": str(parent_of_usb)},
            ).status_code
            == 403
        )
        assert (
            lan_client.post(
                "/api/koreader/install-plugin",
                json={"target_dir": str(tmp_path)},
            ).status_code
            == 403
        )

        # Non-loopback targeting plugins inside registered USB target -> 200
        r_lan_install = lan_client.post(
            "/api/koreader/install-plugin",
            json={"target_dir": str(usb_nested)},
        )
        assert r_lan_install.status_code == 200
        assert (usb_nested / "komabubbles.koplugin" / "_meta.lua").is_file()


def test_bubbles_api_chapter_external_cbz_managed_export_and_detect_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import json

    from fastapi.testclient import TestClient

    from komahub.main import create_app
    from komahub.models import ConvertRequest, OutputFormat
    from komahub.services import bubbles as bubbles_mod
    from komahub.services.converter import convert_and_export, koreader_partial_md5
    from komahub.services.importer import import_local_path

    _create_stub_koreader_plugin(tmp_path)
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)

    fake_backend = _FakeBackend(
        boxes=[
            {"x": 0.10, "y": 0.12, "w": 0.22, "h": 0.18, "kind": "bubble", "conf": 0.88},
            {"x": 0.65, "y": 0.10, "w": 0.24, "h": 0.20, "kind": "bubble", "conf": 0.94},
        ],
        panels=[(0.0, 0.0, 1.0, 1.0)],
    )
    monkeypatch.setattr(bubbles_mod, "get_default_backend", lambda settings: fake_backend)

    # Also test routes_bubbles uses the mocked backend regardless of import style
    import komahub.api.routes_bubbles as routes_bubbles_mod

    monkeypatch.setattr(routes_bubbles_mod, "get_default_backend", lambda settings: fake_backend)

    with TestClient(app) as client:
        db = app.state.db

        # Status & Reorder without PyTorch
        r_status = client.get("/api/bubbles/status")
        assert r_status.status_code == 200
        assert set(r_status.json().keys()) >= {
            "available",
            "device",
            "gpu_name",
            "vram_gb",
            "cuda_warning",
            "models_ready",
            "missing_packages",
            "engine",
        }

        r_reorder = client.post(
            "/api/bubbles/reorder",
            json={
                "bubbles": [
                    {"x": 0.10, "y": 0.10, "w": 0.20, "h": 0.20, "kind": "bubble", "conf": 0.9},
                    {"x": 0.70, "y": 0.10, "w": 0.20, "h": 0.20, "kind": "bubble", "conf": 0.9},
                ],
                "page_w": 800,
                "page_h": 1200,
                "direction": "rtl",
            },
        )
        assert r_reorder.status_code == 200
        reordered = r_reorder.json()["bubbles"]
        assert len(reordered) == 2
        assert reordered[0]["x"] > reordered[1]["x"]

        # External CBZ workflow (sidecar, never mutating CBZ mtime)
        ext_dir = tmp_path / "external_cbz"
        ext_dir.mkdir()
        ext_cbz = ext_dir / "Vol 01.cbz"
        with zipfile.ZipFile(ext_cbz, "w", compression=zipfile.ZIP_STORED) as zf:
            buf = io.BytesIO()
            Image.new("RGB", (2000, 1000), (245, 245, 245)).save(buf, format="PNG")
            zf.writestr("0001.png", buf.getvalue())
            buf2 = io.BytesIO()
            Image.new("RGB", (600, 900), (235, 235, 235)).save(buf2, format="WEBP")
            zf.writestr("0002.webp", buf2.getvalue())

        corrupt_cbz = ext_dir / "broken.cbz"
        corrupt_cbz.write_bytes(b"not a zip")

        orig_mtime_ns = ext_cbz.stat().st_mtime_ns

        r_list = client.get("/api/bubbles/cbz/list", params={"dir": str(ext_dir)})
        assert r_list.status_code == 200
        items = r_list.json()["items"]
        assert len(items) == 2
        vol_item = next(i for i in items if i["name"] == "Vol 01.cbz")
        assert vol_item["has_bubbles"] is False
        assert vol_item["page_count"] == 2

        # 1-based validation & corrupt CBZ -> 400 (never 500)
        assert client.get("/api/bubbles/cbz/page-image", params={"path": str(ext_cbz), "page": 0}).status_code == 422
        assert client.get("/api/bubbles/cbz/page-image", params={"path": str(ext_cbz), "page": 9}).status_code == 400
        assert client.get("/api/bubbles/cbz/page-image", params={"path": str(corrupt_cbz), "page": 1}).status_code == 400

        # Page image resizes max side to 1400px JPEG q=85 and uses LRU cache keyed by (path, mtime_ns, page)
        decode_calls = {"n": 0}
        orig_open_page = routes_bubbles_mod.open_cbz_page_image

        def spy_open_page(zf, entry_name):
            decode_calls["n"] += 1
            return orig_open_page(zf, entry_name)

        monkeypatch.setattr(routes_bubbles_mod, "open_cbz_page_image", spy_open_page)
        r_img = client.get("/api/bubbles/cbz/page-image", params={"path": str(ext_cbz), "page": 1})
        assert r_img.status_code == 200
        assert r_img.headers["content-type"] == "image/jpeg"
        with Image.open(io.BytesIO(r_img.content)) as rendered:
            assert max(rendered.size) <= 1400
            assert rendered.format == "JPEG"
        assert decode_calls["n"] == 1
        r_img_cached = client.get("/api/bubbles/cbz/page-image", params={"path": str(ext_cbz), "page": 1})
        assert r_img_cached.status_code == 200
        assert decode_calls["n"] == 1
        assert len(routes_bubbles_mod._PAGE_IMAGE_CACHE) <= 24
        monkeypatch.setattr(routes_bubbles_mod, "open_cbz_page_image", orig_open_page)

        r_put_ext = client.put(
            "/api/bubbles/cbz/page",
            params={"path": str(ext_cbz), "page": 1},
            json={
                "bubbles": [{"x": 0.2, "y": 0.3, "w": 0.25, "h": 0.2, "kind": "manual", "conf": 1.0}],
                "direction": "rtl",
                "edited": True,
            },
        )
        assert r_put_ext.status_code == 200
        put_ext = r_put_ext.json()
        assert put_ext["saved"] is True
        assert put_ext["page"] == 1
        assert put_ext["manually_edited"] is True
        assert put_ext["target"] == "sidecar"
        assert ext_cbz.stat().st_mtime_ns == orig_mtime_ns
        sidecar = sidecar_path_for_cbz(ext_cbz)
        assert sidecar.is_file()
        loaded_sidecar = load_bubble_map(sidecar, expected_pages=2)
        assert loaded_sidecar is not None
        assert loaded_sidecar["pages"]["1"]["edited"] is True

        r_list2 = client.get("/api/bubbles/cbz/list", params={"dir": str(ext_dir)})
        vol_item2 = next(i for i in r_list2.json()["items"] if i["name"] == "Vol 01.cbz")
        assert vol_item2["has_bubbles"] is True
        assert vol_item2["bubble_count"] == 1
        assert vol_item2["manually_edited"] is True

        # Library chapter workflow + managed export (export_id without path)
        src_dir = tmp_path / "ApiManga" / "Cap 01"
        src_dir.mkdir(parents=True)
        _make_chapter_folder(src_dir, 2)
        imported = import_local_path(cfg, db, str(src_dir.parent), series_title="ApiManga")
        sid = int(imported["series"]["id"])
        cid = int(imported["chapters"][0]["id"])

        r_ch_get = client.get(f"/api/bubbles/chapter/{cid}")
        assert r_ch_get.status_code == 200
        assert r_ch_get.json()["page_count"] == 2

        r_ch_put = client.put(
            f"/api/bubbles/chapter/{cid}/page/1",
            json={
                "bubbles": [{"x": 0.5, "y": 0.2, "w": 0.3, "h": 0.2, "kind": "manual", "conf": 1.0}],
                "edited": True,
            },
        )
        assert r_ch_put.status_code == 200
        assert r_ch_put.json()["saved"] is True
        assert r_ch_put.json()["manually_edited"] is True

        # Create managed CBZ and PDF exports
        cbz_exp = convert_and_export(
            cfg,
            db,
            ConvertRequest(series_id=sid, chapter_ids=[cid], output_format=OutputFormat.CBZ),
        )
        pdf_exp = convert_and_export(
            cfg,
            db,
            ConvertRequest(series_id=sid, chapter_ids=[cid], output_format=OutputFormat.PDF),
        )
        exp_id = int(cbz_exp["id"])
        pdf_id = int(pdf_exp["id"])
        old_size = int(cbz_exp["file_size"])
        old_hash = str(cbz_exp["kosync_hash"])

        # ExportOut never leaks server file_path
        r_exports = client.get("/api/exports")
        assert r_exports.status_code == 200
        assert all("file_path" not in item for item in r_exports.json())

        # Non-CBZ export rejected with 400; missing export -> 404
        assert client.get("/api/bubbles/cbz", params={"export_id": pdf_id}).status_code == 400
        assert client.get("/api/bubbles/cbz", params={"export_id": 999999}).status_code == 404

        r_exp_get = client.get("/api/bubbles/cbz", params={"export_id": exp_id})
        assert r_exp_get.status_code == 200
        exp_payload = r_exp_get.json()
        assert exp_payload["export_id"] == exp_id
        assert exp_payload["page_count"] == 2
        assert "file_path" not in exp_payload

        r_exp_img = client.get("/api/bubbles/cbz/page-image", params={"export_id": exp_id, "page": 1})
        assert r_exp_img.status_code == 200
        assert r_exp_img.headers["content-type"] == "image/jpeg"

        r_exp_put = client.put(
            "/api/bubbles/cbz/page",
            params={"export_id": exp_id, "page": 1},
            json={
                "bubbles": [
                    {"x": 0.12, "y": 0.18, "w": 0.25, "h": 0.22, "kind": "manual", "conf": 1.0},
                    {"x": 0.62, "y": 0.14, "w": 0.24, "h": 0.20, "kind": "manual", "conf": 1.0},
                ],
                "edited": True,
            },
        )
        assert r_exp_put.status_code == 200
        assert r_exp_put.json()["target"] == "embedded"

        managed_path = Path(cbz_exp["file_path"])
        with zipfile.ZipFile(managed_path, "r") as zf:
            assert "KomaBubbles.json" in zf.namelist()
            embedded = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
        assert embedded["manually_edited"] is True
        assert len(embedded["pages"]["1"]["bubbles"]) == 2

        refreshed = db.get_export(exp_id)
        assert refreshed is not None
        assert refreshed["file_size"] == managed_path.stat().st_size
        assert refreshed["kosync_hash"] == koreader_partial_md5(managed_path)
        assert (refreshed["file_size"], refreshed["kosync_hash"]) != (old_size, old_hash)

        # Single-page AI detection for chapter and export_id
        r_det_ch = client.post(
            "/api/bubbles/detect-page",
            json={"chapter_id": cid, "page": 1, "direction": "rtl"},
        )
        assert r_det_ch.status_code == 200
        det_ch = r_det_ch.json()
        assert det_ch["page"] == 1
        assert det_ch["edited"] is False
        assert len(det_ch["bubbles"]) == 2
        assert det_ch["bubbles"][0]["x"] > det_ch["bubbles"][1]["x"]

        r_det_exp = client.post(
            "/api/bubbles/detect-page",
            json={"export_id": exp_id, "page": 1, "direction": "rtl"},
        )
        assert r_det_exp.status_code == 200
        assert len(r_det_exp.json()["bubbles"]) == 2

        # Corrupt managed export CBZ returns 400 without leaking server file_path
        bad_exp_path = cfg.exports_dir / "corrupt_managed.cbz"
        bad_exp_path.parent.mkdir(parents=True, exist_ok=True)
        bad_exp_path.write_bytes(b"corrupt zip bytes")
        bad_exp = db.create_export(
            series_id=sid,
            title="Corrupt Managed",
            fmt="cbz",
            preset_id="koreader",
            file_path=str(bad_exp_path),
            file_size=bad_exp_path.stat().st_size,
            original_size=100,
            kosync_hash="deadbeef",
            page_count=1,
            chapter_ids=[cid],
        )
        bad_exp_id = int(bad_exp["id"])
        for resp in (
            client.get("/api/bubbles/cbz", params={"export_id": bad_exp_id}),
            client.get("/api/bubbles/cbz/page-image", params={"export_id": bad_exp_id, "page": 1}),
            client.put(
                "/api/bubbles/cbz/page",
                params={"export_id": bad_exp_id, "page": 1},
                json={"bubbles": [], "edited": True},
            ),
            client.post("/api/bubbles/detect-page", json={"export_id": bad_exp_id, "page": 1}),
        ):
            assert resp.status_code == 400
            detail = resp.json().get("detail", "")
            assert str(bad_exp_path) not in detail
            assert str(bad_exp_path).replace("\\", "/") not in detail
            assert bad_exp_path.name not in resp.text
            assert str(cfg.exports_dir) not in detail

        # Corrupt write_embedded_bubbles_json_atomic error is also sanitized on managed export_id
        orig_write_emb = routes_bubbles_mod.write_embedded_bubbles_json_atomic

        def fail_write(_path, _payload):
            raise ValueError(f"Invalid CBZ archive '{managed_path}': simulated failure")

        monkeypatch.setattr(routes_bubbles_mod, "write_embedded_bubbles_json_atomic", fail_write)
        r_write_err = client.put(
            "/api/bubbles/cbz/page",
            params={"export_id": exp_id, "page": 1},
            json={"bubbles": [], "edited": True},
        )
        assert r_write_err.status_code == 400
        write_detail = r_write_err.json().get("detail", "")
        assert str(managed_path) not in write_detail
        assert str(managed_path).replace("\\", "/") not in write_detail
        assert managed_path.name not in r_write_err.text
        monkeypatch.setattr(routes_bubbles_mod, "write_embedded_bubbles_json_atomic", orig_write_emb)

        # Plugin zip packaging & USB install (using stub .lua files)
        r_zip = client.get("/api/koreader/komabubbles.zip")
        assert r_zip.status_code == 200
        assert r_zip.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            names = set(zf.namelist())
        assert "komabubbles.koplugin/_meta.lua" in names
        assert "komabubbles.koplugin/main.lua" in names

        install_root = tmp_path / "usb_koreader" / "plugins"
        r_inst = client.post("/api/koreader/install-plugin", json={"target_dir": str(install_root)})
        assert r_inst.status_code == 200
        inst_body = r_inst.json()
        assert inst_body["installed"] is True
        assert Path(inst_body["destination"]) == install_root / "komabubbles.koplugin"
        assert (install_root / "komabubbles.koplugin" / "_meta.lua").is_file()
        assert (install_root / "komabubbles.koplugin" / "main.lua").is_file()

        # Async scan & model-download endpoints return 202 JobOut
        from komahub.services import jobs as jobs_mod

        monkeypatch.setattr(
            jobs_mod,
            "download_bubble_models",
            lambda settings, progress_cb=None: {"models_ready": True},
        )
        monkeypatch.setattr(jobs_mod, "get_default_backend", lambda settings: fake_backend)
        r_dl = client.post("/api/bubbles/models/download")
        assert r_dl.status_code == 202
        assert r_dl.json()["kind"] == "bubble_model_download"

        r_scan_ch = client.post(f"/api/bubbles/scan/chapter/{cid}", json={"scan_mode": "force"})
        assert r_scan_ch.status_code == 202
        assert r_scan_ch.json()["kind"] == "bubble_scan"

        r_scan_cbz = client.post("/api/bubbles/scan/cbz", json={"path": str(ext_cbz), "scan_mode": "missing_only"})
        assert r_scan_cbz.status_code == 202
        assert r_scan_cbz.json()["kind"] == "bubble_scan"

        app.state.jobs._executor.shutdown(wait=True)
        for jid in (r_dl.json()["id"], r_scan_ch.json()["id"], r_scan_cbz.json()["id"]):
            final = app.state.jobs.get_job(jid)
            assert final is not None and final.status == "completed"


def test_cli_backward_compatible_and_bubbles_subcommands():
    from komahub.cli import build_parser

    parser = build_parser()
    srv_args = parser.parse_args(["--port", "9001", "--reload"])
    assert srv_args.command is None
    assert srv_args.port == 9001
    assert srv_args.reload is True

    st_args = parser.parse_args(["bubbles", "status"])
    assert st_args.command == "bubbles"
    assert st_args.bubbles_command == "status"

    dl_args = parser.parse_args(["bubbles", "download-models"])
    assert dl_args.command == "bubbles"
    assert dl_args.bubbles_command == "download-models"

    scan_args = parser.parse_args(["bubbles", "scan", r"F:\books\mangas", "--mode", "missing_only"])
    assert scan_args.command == "bubbles"
    assert scan_args.bubbles_command == "scan"
    assert scan_args.path == r"F:\books\mangas"
    assert scan_args.mode == "missing_only"
    assert scan_args.direction == "rtl"
    assert scan_args.conf == pytest.approx(0.35)
    assert scan_args.include_free_text is False

    inst_args = parser.parse_args(["bubbles", "install-plugin", r"F:\koreader\plugins"])
    assert inst_args.command == "bubbles"
    assert inst_args.bubbles_command == "install-plugin"
    assert inst_args.target_dir == r"F:\koreader\plugins"

    import os

    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else src_dir
    script = (
        "import sys\n"
        "from komahub.cli import build_parser\n"
        "p = build_parser()\n"
        "p.parse_args(['--port', '9001', '--reload'])\n"
        "p.parse_args(['bubbles', 'status'])\n"
        "p.parse_args(['bubbles', 'scan', r'F:\\books\\mangas', '--mode', 'missing_only'])\n"
        "heavy = ('torch', 'torchvision', 'transformers', 'ultralytics', 'huggingface_hub', 'safetensors')\n"
        "loaded = [m for m in heavy if m in sys.modules]\n"
        "assert not loaded, f'Heavy AI packages imported by CLI parsing: {loaded}'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"CLI lazy import check failed:\n{proc.stdout}\n{proc.stderr}"


def test_web_ui_bubbles_assets_and_dom_ids(tmp_path: Path):
    import re

    from fastapi.testclient import TestClient

    from komahub.main import create_app

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        html = client.get("/").text
        assert "/static/bubbles-editor.js" in html
        assert html.index("/static/bubbles-editor.js") < html.index("/static/app.js")
        js_resp = client.get("/static/bubbles-editor.js")
        assert js_resp.status_code == 200
        js_text = js_resp.text
        # Must be IIFE-wrapped so it never collides with app.js top-level `const $`
        assert not re.search(r"^\s*const\s+\$\s*=", js_text, re.MULTILINE)
        html_ids = set(re.findall(r'id="([^"]+)"', html))
        editor_ids = set(re.findall(r'getElementById\("([^"]+)"\)|querySelector\("#([^"]+)"\)', js_text))
        flat_editor_ids = {a or b for a, b in editor_ids if (a or b)}
        assert not (flat_editor_ids - html_ids), f"Missing DOM IDs for bubbles-editor.js: {flat_editor_ids - html_ids}"
        for dom_id in (
            "conv-generate-bubbles",
            "conv-bubbles-pill",
            "vol-generate-bubbles",
            "watch-generate-bubbles",
            "pref-generate-bubbles",
            "pref-bubble-confidence",
            "pref-bubble-free-text",
            "bubbles-ai-status-card",
            "bubbles-cuda-warning",
            "btn-install-koreader-plugin",
            "bubbles-cbz-list",
            "modal-bubble-editor",
            "bubble-editor-canvas",
            "bubble-editor-list",
            "bubble-preview-canvas",
            "btn-bubble-save",
        ):
            assert dom_id in html_ids

        # Regression checks for Findings 1 & 2 in app.js
        app_js = client.get("/static/app.js").text
        apply_m = re.search(r"function applyPreferences\(prefs\)\s*\{(.*?)\n\}", app_js, re.DOTALL)
        assert apply_m is not None
        assert "#pref-bubble-confidence" in apply_m.group(1)
        assert "#pref-bubble-free-text" in apply_m.group(1)
        assert "state.watchGenerateBubbles" in app_js
        assert "watchBubEl.disabled" in app_js
        assert "state.watchGenerateBubblesDirty" in app_js
        assert "state.watchBubbleConfidence" in app_js
        assert "state.watchIncludeFreeText" in app_js
        assert "bubble_confidence: state.watchBubbleConfidence" in app_js
        assert "include_free_text: state.watchIncludeFreeText" in app_js
        assert "editRevision" in js_text
        assert "enforceMinSize" in js_text
        assert r"/^\d+$/.test(raw)" in js_text


def test_scan_cbz_rescan_unedited_preserves_embedded_edited_pages(tmp_path: Path):
    import json

    from komahub.services.cbz_loader import write_embedded_bubbles_json_atomic

    cbz = tmp_path / "exported.cbz"
    _make_cbz(cbz, 2)
    embedded_payload = {
        "schema_version": 1,
        "engine": "manual-editor",
        "direction": "rtl",
        "source_pages": 2,
        "manually_edited": True,
        "updated_at": "2026-12-25T00:00:00+00:00",
        "pages": {
            "1": {
                "w": 400,
                "h": 600,
                "spread": False,
                "edited": True,
                "bubbles": [{"x": 0.25, "y": 0.25, "w": 0.2, "h": 0.2, "kind": "manual", "conf": 1.0}],
            },
            "2": {
                "w": 400,
                "h": 600,
                "spread": False,
                "edited": False,
                "bubbles": [],
            },
        },
    }
    write_embedded_bubbles_json_atomic(cbz, embedded_payload)
    sidecar = sidecar_path_for_cbz(cbz)
    assert not sidecar.exists()

    backend = _FakeBackend()
    res = scan_cbz_file(cbz, backend=backend, scan_mode="rescan_unedited")
    assert res["scanned_pages"] == 1
    assert backend.calls == 1
    loaded = load_bubble_map(sidecar, expected_pages=2)
    assert loaded is not None
    assert loaded["manually_edited"] is True
    assert loaded["pages"]["1"]["edited"] is True
    assert loaded["pages"]["1"]["bubbles"][0]["kind"] == "manual"
    assert loaded["pages"]["2"]["edited"] is False
    assert loaded["pages"]["2"]["w"] == 400
    assert loaded["pages"]["2"]["h"] == 600

    # Corrupt sidecar also falls back to embedded KomaBubbles.json under rescan_unedited
    sidecar.write_text("{corrupt json", encoding="utf-8")
    backend2 = _FakeBackend()
    res2 = scan_cbz_file(cbz, backend=backend2, scan_mode="rescan_unedited")
    assert res2["scanned_pages"] == 1
    assert backend2.calls == 1
    reloaded = load_bubble_map(sidecar, expected_pages=2)
    assert reloaded is not None
    assert reloaded["pages"]["1"]["edited"] is True
    assert reloaded["pages"]["1"]["bubbles"][0]["kind"] == "manual"
    # Embedded archive content stayed untouched
    with zipfile.ZipFile(cbz, "r") as zf:
        emb_after = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
    assert emb_after["pages"]["1"]["bubbles"][0]["kind"] == "manual"


def test_concurrent_put_bubble_updates_preserve_all_pages_and_leave_no_tmp(tmp_path: Path):
    import json
    from concurrent.futures import ThreadPoolExecutor

    from fastapi.testclient import TestClient

    from komahub.main import create_app
    from komahub.models import ConvertRequest, OutputFormat
    from komahub.services.converter import convert_and_export, koreader_partial_md5
    from komahub.services.importer import import_local_path

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        db = app.state.db
        src_dir = tmp_path / "ConcManga" / "Cap 01"
        src_dir.mkdir(parents=True)
        _make_chapter_folder(src_dir, 4)
        imported = import_local_path(cfg, db, str(src_dir.parent), series_title="ConcManga")
        sid = int(imported["series"]["id"])
        cid = int(imported["chapters"][0]["id"])
        chap_folder = Path(imported["chapters"][0]["folder_path"])

        def put_chap(page_num: int):
            return client.put(
                f"/api/bubbles/chapter/{cid}/page/{page_num}",
                json={
                    "bubbles": [
                        {"x": 0.1 * page_num, "y": 0.1, "w": 0.15, "h": 0.15, "kind": "manual", "conf": 1.0}
                    ],
                    "edited": True,
                },
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            resps = list(pool.map(put_chap, [1, 2, 3, 4]))
        assert all(r.status_code == 200 for r in resps)
        chap_bmap = load_bubble_map(chap_folder / "bubbles.json", expected_pages=4)
        assert chap_bmap is not None
        assert set(chap_bmap["pages"].keys()) == {"1", "2", "3", "4"}
        assert not list(chap_folder.glob("*.tmp"))

        exp = convert_and_export(
            cfg,
            db,
            ConvertRequest(series_id=sid, chapter_ids=[cid], output_format=OutputFormat.CBZ),
        )
        exp_id = int(exp["id"])
        exp_path = Path(exp["file_path"])

        def put_export(page_num: int):
            return client.put(
                "/api/bubbles/cbz/page",
                params={"export_id": exp_id, "page": page_num},
                json={
                    "bubbles": [
                        {"x": 0.1 * page_num, "y": 0.2, "w": 0.15, "h": 0.15, "kind": "manual", "conf": 1.0}
                    ],
                    "edited": True,
                },
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            exp_resps = list(pool.map(put_export, [1, 2, 3, 4]))
        assert all(r.status_code == 200 for r in exp_resps)
        with zipfile.ZipFile(exp_path, "r") as zf:
            emb = json.loads(zf.read("KomaBubbles.json").decode("utf-8"))
        assert set(emb["pages"].keys()) == {"1", "2", "3", "4"}
        refreshed = db.get_export(exp_id)
        assert refreshed is not None
        assert refreshed["file_size"] == exp_path.stat().st_size
        assert refreshed["kosync_hash"] == koreader_partial_md5(exp_path)
        assert not list(exp_path.parent.glob("*.tmp"))


def test_confidence_bounds_and_final_cancel_guard_in_bubble_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from pydantic import ValidationError

    from komahub.db import Database
    from komahub.models import BubbleDetectPageRequest, BubbleScanRequest
    from komahub.services import jobs as jobs_mod
    from komahub.services.importer import import_local_path
    from komahub.services.jobs import JobManager

    for bad_conf in (0.04, 0.96):
        with pytest.raises(ValidationError):
            BubbleScanRequest(confidence=bad_conf)
        with pytest.raises(ValidationError):
            BubbleDetectPageRequest(page=1, confidence=bad_conf)

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    cfg.ensure_directories()
    db = Database(cfg.db_path)
    jobs = JobManager(cfg, db, max_workers=1)

    # Trigger cancellation right before completion (after underlying helper returns)
    def _cancel_running_job() -> None:
        with jobs._lock:
            for jid, job in jobs._jobs.items():
                if job.status == "running":
                    jobs._cancel_flags[jid].set()

    def cancel_after_download(settings, progress_cb=None):
        _cancel_running_job()
        return {"models_ready": True}

    monkeypatch.setattr(jobs_mod, "download_bubble_models", cancel_after_download)
    dl_job = jobs.submit_bubble_model_download()

    src_dir = tmp_path / "CancelCh" / "Cap 01"
    src_dir.mkdir(parents=True)
    _make_chapter_folder(src_dir, 1)
    imported = import_local_path(cfg, db, str(src_dir.parent), series_title="CancelCh")
    chap = imported["chapters"][0]

    def cancel_after_scan_chapter(*args, **kwargs):
        _cancel_running_job()
        return {"skipped": False, "scanned_pages": 1, "source_pages": 1}

    monkeypatch.setattr(jobs_mod, "scan_chapter_bubbles", cancel_after_scan_chapter)
    ch_job = jobs.submit_bubble_scan_chapter(
        int(chap["id"]),
        BubbleScanRequest(scan_mode="force"),
        backend=_FakeBackend(),
    )

    cbz_path = tmp_path / "cancel_final.cbz"
    _make_cbz(cbz_path, n_pages=1)

    def cancel_after_scan_cbz(*args, **kwargs):
        _cancel_running_job()
        return {"scanned_files": 1, "skipped_files": 0}

    monkeypatch.setattr(jobs_mod, "scan_cbz_path", cancel_after_scan_cbz)
    cbz_job = jobs.submit_bubble_scan_cbz(
        cbz_path,
        BubbleScanRequest(scan_mode="force"),
        backend=_FakeBackend(),
    )

    jobs._executor.shutdown(wait=True)
    for jid in (dl_job.id, ch_job.id, cbz_job.id):
        final = jobs.get_job(jid)
        assert final is not None
        assert final.status == "cancelled"


def test_targets_security_loopback_unc_and_drive_root_guard(tmp_path: Path):
    from fastapi.testclient import TestClient

    from komahub.api.routes_bubbles import _export_target_roots
    from komahub.main import create_app

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    valid_dir = tmp_path / "usb_target"
    valid_dir.mkdir(parents=True)

    with TestClient(app) as local_client:
        # UNC paths (including mixed slashes) and filesystem/drive roots rejected on loopback
        for bad_path in (
            r"\\server\share\books",
            "//server/share/books",
            r"\/server/share/books",
            r"/\server/share/books",
            "C:\\",
            "C:/",
            "/",
        ):
            r_bad = local_client.post("/api/targets", json={"name": "Bad", "path": bad_path})
            assert r_bad.status_code == 400, f"Expected 400 for {bad_path!r}, got {r_bad.status_code}"

        r_ok = local_client.post("/api/targets", json={"name": "Valid USB", "path": str(valid_dir)})
        assert r_ok.status_code == 201
        target_id = int(r_ok.json()["id"])

        # Drive-root row injected directly into DB is ignored by _export_target_roots()
        root_str = str(Path(valid_dir.anchor or "/"))
        app.state.db.create_export_target("Root Inject", root_str)
        roots = _export_target_roots(app.state.db)
        assert valid_dir.resolve() in roots
        assert all(r != r.parent for r in roots)

    with TestClient(app, client=("192.168.1.99", 51234)) as lan_client:
        assert (
            lan_client.post("/api/targets", json={"name": "LAN Evil", "path": str(valid_dir)}).status_code
            == 403
        )
        assert lan_client.delete(f"/api/targets/{target_id}").status_code == 403

    with TestClient(app) as local_client:
        assert local_client.delete(f"/api/targets/{target_id}").status_code == 200


def test_managed_export_unlinks_stale_sidecar_and_missing_only_skips_embedded(tmp_path: Path):
    import json

    from fastapi.testclient import TestClient

    from komahub.main import create_app
    from komahub.models import ConvertRequest, OutputFormat
    from komahub.services.cbz_loader import write_embedded_bubbles_json_atomic
    from komahub.services.converter import convert_and_export
    from komahub.services.importer import import_local_path

    # 1. Managed export PUT unlinks stale adjacent .bubbles.json sidecar
    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        db = app.state.db
        src_dir = tmp_path / "StaleSidecar" / "Cap 01"
        src_dir.mkdir(parents=True)
        _make_chapter_folder(src_dir, 2)
        imported = import_local_path(cfg, db, str(src_dir.parent), series_title="StaleSidecar")
        exp = convert_and_export(
            cfg,
            db,
            ConvertRequest(
                series_id=int(imported["series"]["id"]),
                chapter_ids=[int(imported["chapters"][0]["id"])],
                output_format=OutputFormat.CBZ,
            ),
        )
        exp_path = Path(exp["file_path"])
        stale_sidecar = sidecar_path_for_cbz(exp_path)
        save_bubble_map_atomic(
            stale_sidecar,
            {
                "schema_version": 1,
                "engine": "stale",
                "direction": "rtl",
                "source_pages": 2,
                "manually_edited": False,
                "updated_at": "2026-01-01T00:00:00+00:00",
                "pages": {},
            },
        )
        assert stale_sidecar.is_file()
        r_put = client.put(
            "/api/bubbles/cbz/page",
            params={"export_id": int(exp["id"]), "page": 1},
            json={
                "bubbles": [{"x": 0.2, "y": 0.2, "w": 0.3, "h": 0.2, "kind": "manual", "conf": 1.0}],
                "edited": True,
            },
        )
        assert r_put.status_code == 200
        assert r_put.json()["target"] == "embedded"
        assert not stale_sidecar.exists()

    # 2. missing_only skips CBZ with valid embedded KomaBubbles.json without writing a sidecar
    emb_cbz = tmp_path / "already_embedded.cbz"
    _make_cbz(emb_cbz, 2)
    write_embedded_bubbles_json_atomic(
        emb_cbz,
        {
            "schema_version": 1,
            "engine": "mock-detector",
            "direction": "rtl",
            "source_pages": 2,
            "manually_edited": False,
            "updated_at": "2026-12-25T00:00:00+00:00",
            "pages": {
                "1": {"w": 400, "h": 600, "spread": False, "edited": False, "bubbles": []},
                "2": {"w": 400, "h": 600, "spread": False, "edited": False, "bubbles": []},
            },
        },
    )
    backend = _FakeBackend()
    res = scan_cbz_file(emb_cbz, backend=backend, scan_mode="missing_only")
    assert res["skipped"] is True
    assert res["scanned_pages"] == 0
    assert backend.calls == 0
    assert not sidecar_path_for_cbz(emb_cbz).exists()
    with zipfile.ZipFile(emb_cbz, "r") as zf:
        assert json.loads(zf.read("KomaBubbles.json").decode("utf-8"))["source_pages"] == 2


def test_symlink_escape_skipped_in_scan_cbz_path_and_list_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from fastapi.testclient import TestClient

    from komahub.main import create_app

    root_dir = tmp_path / "watched"
    outside_dir = tmp_path / "outside"
    root_dir.mkdir()
    outside_dir.mkdir()
    safe_cbz = root_dir / "safe.cbz"
    outside_cbz = outside_dir / "secret.cbz"
    _make_cbz(safe_cbz, 1)
    _make_cbz(outside_cbz, 1)

    escape_entry = root_dir / "escape.cbz"
    try:
        escape_entry.symlink_to(outside_cbz)
    except OSError:
        # Windows without Developer Mode/admin cannot create symlinks; simulate escape via Path.resolve.
        escape_entry.write_bytes(b"placeholder")
        orig_resolve = Path.resolve

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            if self.name == "escape.cbz":
                return orig_resolve(outside_cbz, strict=strict)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)

    backend = _FakeBackend()
    scan_res = scan_cbz_path(root_dir, backend=backend)
    assert scan_res["total_files"] == 1
    assert [Path(r["cbz_path"]).name for r in scan_res["results"]] == ["safe.cbz"]

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        r_list = client.get("/api/bubbles/cbz/list", params={"dir": str(root_dir)})
        assert r_list.status_code == 200
        assert [item["name"] for item in r_list.json()["items"]] == ["safe.cbz"]


def test_native_path_picker_endpoint_security_lock_and_ui_buttons(tmp_path: Path, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from komahub.main import create_app
    from komahub.services import native_picker

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)

    with TestClient(app) as client:
        # 1. Verify all 5 local path inputs expose native OS picker buttons in index.html
        html = client.get("/").text
        for target_id in (
            "imp-local-path",
            "koreader-plugin-install-path",
            "bubbles-cbz-dir",
            "watch-folder-input",
            "target-path",
        ):
            assert f'data-pick-target="{target_id}"' in html
        assert 'data-pick-target="imp-local-path" data-pick-mode="directory"' in html
        assert 'data-pick-target="imp-local-path" data-pick-mode="file"' in html
        app_js = client.get("/static/app.js").text
        assert '"/api/system/pick-path"' in app_js
        assert '"Content-Type": "application/json"' in app_js.split('"/api/system/pick-path"', 1)[1][:160]

        # 2. UNC initial_dir is rejected unconditionally
        r_unc = client.post("/api/system/pick-path", json={"mode": "directory", "initial_dir": r"\/evil\share"})
        assert r_unc.status_code in (400, 403)

        # 3. Mock subprocess selection (file & directory) and cancel
        picked_dir = tmp_path / "Mangás PT-BR"
        picked_dir.mkdir()

        def fake_run_ok(cmd, **kwargs):
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps({"path": str(picked_dir)}, ensure_ascii=False),
                stderr="",
            )

        monkeypatch.setattr(native_picker.subprocess, "run", fake_run_ok)
        r_ok = client.post("/api/system/pick-path", json={"mode": "directory", "initial_dir": str(tmp_path)})
        assert r_ok.status_code == 200
        assert r_ok.json() == {"path": str(picked_dir), "cancelled": False}

        def fake_run_cancel(cmd, **kwargs):
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout='{"path": ""}', stderr="")

        monkeypatch.setattr(native_picker.subprocess, "run", fake_run_cancel)
        r_cancel = client.post("/api/system/pick-path", json={"mode": "file"})
        assert r_cancel.status_code == 200
        assert r_cancel.json() == {"path": "", "cancelled": True}

        # 4. Concurrent picker lock returns 409 Conflict
        assert native_picker._PICKER_LOCK.acquire(blocking=False)
        try:
            r_busy = client.post("/api/system/pick-path", json={"mode": "directory"})
            assert r_busy.status_code == 409
        finally:
            native_picker._PICKER_LOCK.release()

    # 5. Non-loopback LAN client is blocked with 403
    lan_app = create_app(cfg)
    with TestClient(lan_app, client=("192.168.1.50", 54321)) as lan_client:
        r_lan = lan_client.post("/api/system/pick-path", json={"mode": "directory"})
        assert r_lan.status_code == 403


def test_async_local_import_job_reports_progress_and_ui_has_progress_bars(tmp_path: Path):
    from fastapi.testclient import TestClient

    from komahub.main import create_app

    src_series = tmp_path / "Minha Serie"
    src_series.mkdir()
    _make_cbz(src_series / "Vol 01.cbz", n_pages=2)
    _make_cbz(src_series / "Vol 02.cbz", n_pages=3)

    cfg = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(cfg)
    with TestClient(app) as client:
        # UNC rejected
        r_unc = client.post("/api/import/local/async", json={"path": r"\\evil\share\a.cbz"})
        assert r_unc.status_code in (400, 403)

        # Missing path returns 404
        r_404 = client.post("/api/import/local/async", json={"path": str(tmp_path / "nao_existe")})
        assert r_404.status_code == 404

        # Valid folder queues async job and completes with real result_meta
        r_job = client.post("/api/import/local/async", json={"path": str(src_series)})
        assert r_job.status_code == 202
        job_id = r_job.json()["id"]

        final_job = None
        for _ in range(80):
            cur = client.get(f"/api/jobs/{job_id}").json()
            if cur["status"] in ("completed", "failed", "cancelled"):
                final_job = cur
                break
            time.sleep(0.05)

        assert final_job is not None
        assert final_job["status"] == "completed", final_job
        assert final_job["progress"] == 100.0
        assert final_job["result_meta"]["chapters_count"] == 2
        assert final_job["result_meta"]["series_id"] >= 1

        # UI assets include progress bar helper, async import endpoint, and indeterminate CSS
        app_js = client.get("/static/app.js").text
        styles_css = client.get("/static/styles.css").text
        assert "function renderInlineProgress(" in app_js
        assert "/api/import/local/async" in app_js
        assert "uploadFormWithProgress(" in app_js
        assert ".progress-fill.indeterminate" in styles_css







