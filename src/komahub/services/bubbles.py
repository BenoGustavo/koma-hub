from __future__ import annotations

import importlib.metadata
import re
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any, Callable, Protocol

from PIL import Image

from komahub.config import Settings
from komahub.services.bubbles_core import (
    ENGINE_NAME,
    filter_and_deduplicate_detections,
    load_bubble_map,
    merge_scan_pages,
    path_lock,
    reorder_page_bubbles,
    save_bubble_map_atomic,
    sidecar_path_for_cbz,
    validate_bubble_map,
)
from komahub.services.cbz_loader import (
    list_cbz_image_entries,
    mupdf_natcasecmp_key,
    open_cbz_page_image,
    read_embedded_bubbles_json,
)
from komahub.services.imaging import list_sorted_images
from komahub.services.panels import detect_panels_from_image

BUBBLE_MODEL_ID = "ogkalu/comic-text-and-bubble-detector"
PANEL_MODEL_REPO = "mosesb/best-comic-panel-detection"
PANEL_MODEL_FILENAME = "best.pt"
CUDA_INSTALL_CMD = (
    'pip install -e ".[bubbles]" --extra-index-url https://download.pytorch.org/whl/cu126'
)

_PACKAGE_FLOORS: tuple[tuple[str, str], ...] = (
    ("torch", "2.3.0"),
    ("torchvision", "0.18.0"),
    ("transformers", "4.49.0"),
    ("ultralytics", "8.3.78"),
    ("huggingface-hub", "0.24.0"),
    ("safetensors", "0.4.3"),
)
_VALID_SCAN_MODES = frozenset({"force", "rescan_unedited", "missing_only"})
_CACHE_CLEAR_INTERVAL = 25
_STDLIB_VERSION_RE = re.compile(
    r"^\s*v?(?P<release>\d+(?:\.\d+)*)"
    r"(?:[._-]?(?P<stage>dev|a|alpha|b|beta|c|rc|pre|preview|post|rev|r)[._-]?(?P<stage_num>\d*))?"
    r"(?:\+[0-9A-Za-z._-]+)?\s*$",
    re.IGNORECASE,
)
_VERSION_STAGE_RANK = {
    "dev": 0,
    "a": 1,
    "alpha": 1,
    "b": 2,
    "beta": 2,
    "c": 3,
    "rc": 3,
    "pre": 3,
    "preview": 3,
    None: 4,
    "post": 5,
    "rev": 5,
    "r": 5,
}

# Re-entrant so direct RtDetrYoloBackend.detect() calls and detect_page_bubbles()
# calls both serialize across threads without self-deadlocking on the same thread.
GPU_LOCK: threading.RLock = threading.RLock()
_BACKEND_CACHE_LOCK = threading.Lock()
_BACKEND_CACHE: dict[Path, BubbleDetectorBackend] = {}


class ScanCancelledError(Exception):
    """Raised when a bubble scan is cancelled via cancel_cb."""


class BubbleDetectorBackend(Protocol):
    engine_name: str

    def detect(
        self, image: Image.Image
    ) -> tuple[list[dict[str, Any]], list[tuple[float, float, float, float]]]: ...


def _validate_scan_mode(scan_mode: str) -> str:
    if scan_mode not in _VALID_SCAN_MODES:
        raise ValueError(f"Unsupported scan_mode: {scan_mode!r}")
    return scan_mode


def _parse_version_fallback(raw: str) -> tuple[tuple[int, ...], int, int] | None:
    match = _STDLIB_VERSION_RE.match(raw)
    if match is None:
        return None
    parts = [int(p) for p in match.group("release").split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    stage = match.group("stage")
    stage_key = stage.lower() if stage is not None else None
    stage_num_raw = match.group("stage_num")
    stage_num = int(stage_num_raw) if stage_num_raw else 0
    return (tuple(parts), _VERSION_STAGE_RANK[stage_key], stage_num)


def _is_version_below(installed: str, min_ver: str) -> bool:
    try:
        from packaging.version import InvalidVersion, Version  # noqa: PLC0415
    except ImportError:
        inst_v = _parse_version_fallback(installed)
        min_v = _parse_version_fallback(min_ver)
        return inst_v is None or min_v is None or inst_v < min_v
    try:
        return Version(installed) < Version(min_ver)
    except InvalidVersion:
        return True


def _check_missing_packages() -> list[str]:
    missing: list[str] = []
    for pkg_name, min_ver in _PACKAGE_FLOORS:
        try:
            installed = importlib.metadata.version(pkg_name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(f"{pkg_name}>={min_ver}")
            continue
        if _is_version_below(installed, min_ver):
            missing.append(f"{pkg_name}>={min_ver} (found {installed})")
    return missing


def _probe_nvidia_smi() -> tuple[str | None, float | None]:
    nvsmi = shutil.which("nvidia-smi")
    if not nvsmi:
        return (None, None)
    try:
        proc = subprocess.run(
            [nvsmi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return (None, None)

    if proc.returncode != 0:
        return (None, None)
    first_line = next((ln.strip() for ln in proc.stdout.splitlines() if ln.strip()), "")
    if not first_line:
        return (None, None)

    parts = [p.strip() for p in first_line.split(",", maxsplit=1)]
    gpu_name = parts[0] or None
    vram_gb: float | None = None
    if len(parts) == 2:
        mem_tokens = parts[1].split()
        if mem_tokens:
            try:
                value = float(mem_tokens[0])
                unit = mem_tokens[1].lower() if len(mem_tokens) > 1 else "mib"
                if unit.startswith("g"):
                    vram_gb = round(value, 2)
                else:
                    vram_gb = round(value / 1024.0, 2)
            except ValueError:
                vram_gb = None
    return (gpu_name, vram_gb)


def _rtdetr_dir_ready(settings: Settings) -> bool:
    rtdetr_dir = settings.models_dir / "rtdetr-v2"
    if not rtdetr_dir.is_dir() or not (rtdetr_dir / "config.json").is_file():
        return False
    return any(
        p.is_file() and p.stat().st_size > 0
        for pattern in ("*.safetensors", "*.bin")
        for p in rtdetr_dir.glob(pattern)
    )


def _panel_weights_ready(settings: Settings) -> bool:
    panel_weights = settings.models_dir / "panels" / PANEL_MODEL_FILENAME
    return panel_weights.is_file() and panel_weights.stat().st_size > 0


def _models_ready(settings: Settings) -> bool:
    return _rtdetr_dir_ready(settings) and _panel_weights_ready(settings)


def get_bubble_ai_status(settings: Settings) -> dict[str, Any]:
    """Probe installed AI packages, CUDA availability, and local model cache readiness."""
    missing_packages = _check_missing_packages()
    models_ready = _models_ready(settings)

    device = "unavailable"
    gpu_name: str | None = None
    vram_gb: float | None = None
    cuda_warning: str | None = None

    try:
        import torch  # noqa: PLC0415
    except (ImportError, OSError):
        torch = None

    if torch is not None:
        if torch.cuda.is_available():
            device = "cuda"
            props = torch.cuda.get_device_properties(0)
            gpu_name = str(props.name)
            vram_gb = round(props.total_memory / (1024**3), 2)
        else:
            device = "cpu"
            gpu_name, vram_gb = _probe_nvidia_smi()
            if gpu_name:
                cuda_warning = (
                    f"NVIDIA GPU detected ({gpu_name}) but PyTorch CUDA is unavailable. "
                    f"Reinstall with: {CUDA_INSTALL_CMD}"
                )

    return {
        "available": (not missing_packages) and device in ("cuda", "cpu"),
        "device": device,
        "gpu_name": gpu_name,
        "vram_gb": vram_gb,
        "cuda_warning": cuda_warning,
        "models_ready": models_ready,
        "missing_packages": missing_packages,
        "engine": ENGINE_NAME,
    }


def download_bubble_models(
    settings: Settings,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Download RT-DETR-v2 bubble detector and YOLO panel detector weights locally."""
    from huggingface_hub import hf_hub_download, snapshot_download  # noqa: PLC0415

    rtdetr_dir = settings.models_dir / "rtdetr-v2"
    panels_dir = settings.models_dir / "panels"
    rtdetr_dir.mkdir(parents=True, exist_ok=True)
    panels_dir.mkdir(parents=True, exist_ok=True)

    if progress_cb is not None:
        progress_cb(0, 2, f"Downloading {BUBBLE_MODEL_ID}...")
    snapshot_download(repo_id=BUBBLE_MODEL_ID, local_dir=str(rtdetr_dir))

    if progress_cb is not None:
        progress_cb(1, 2, f"Downloading {PANEL_MODEL_REPO}/{PANEL_MODEL_FILENAME}...")
    panel_weights = hf_hub_download(
        repo_id=PANEL_MODEL_REPO,
        filename=PANEL_MODEL_FILENAME,
        local_dir=str(panels_dir),
    )

    if progress_cb is not None:
        progress_cb(2, 2, "Bubble detection models ready.")
    return {
        "rtdetr_dir": str(rtdetr_dir),
        "panel_weights": str(panel_weights),
        "models_ready": True,
    }


class RtDetrYoloBackend:
    """Lazy-loading RT-DETR-v2 bubble detector + YOLO panel detector backend."""

    engine_name = ENGINE_NAME

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._loaded = False
        self._torch: Any = None
        self._processor: Any = None
        self._bubble_model: Any = None
        self._panel_model: Any = None
        self._device = "cpu"
        self._id2label: dict[int, str] = {}

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return

        import torch  # noqa: PLC0415
        from transformers import (  # noqa: PLC0415
            AutoImageProcessor,
            AutoModelForObjectDetection,
        )
        from ultralytics import YOLO  # noqa: PLC0415

        device = "cuda" if torch.cuda.is_available() else "cpu"
        rtdetr_dir = self.settings.models_dir / "rtdetr-v2"
        if _rtdetr_dir_ready(self.settings):
            source = str(rtdetr_dir)
            hf_kwargs: dict[str, Any] = {}
        else:
            source = BUBBLE_MODEL_ID
            hf_kwargs = {"cache_dir": str(self.settings.models_dir / "hf_cache")}

        panel_weights_path = self.settings.models_dir / "panels" / PANEL_MODEL_FILENAME
        if not _panel_weights_ready(self.settings):
            raise FileNotFoundError(
                f"Panel detector weights not found at '{panel_weights_path}'. "
                "Run download_bubble_models() first."
            )

        processor = AutoImageProcessor.from_pretrained(source, **hf_kwargs)
        bubble_model = AutoModelForObjectDetection.from_pretrained(source, **hf_kwargs)
        bubble_model = bubble_model.to(device).eval()
        panel_model = YOLO(str(panel_weights_path))

        self._torch = torch
        self._processor = processor
        self._bubble_model = bubble_model
        self._panel_model = panel_model
        self._device = device
        self._id2label = {
            int(k): str(v).lower() for k, v in bubble_model.config.id2label.items()
        }
        self._loaded = True

    def detect(
        self, image: Image.Image
    ) -> tuple[list[dict[str, Any]], list[tuple[float, float, float, float]]]:
        rgb = image.convert("RGB") if image.mode != "RGB" else image
        img_w, img_h = rgb.size
        if img_w <= 0 or img_h <= 0:
            return ([], [])

        with GPU_LOCK:
            self._ensure_loaded()
            torch = self._torch
            raw_boxes: list[dict[str, Any]] = []
            panels: list[tuple[float, float, float, float]] = []

            with torch.inference_mode():
                inputs = self._processor(images=rgb, return_tensors="pt")
                inputs = {
                    k: v.to(self._device) if hasattr(v, "to") else v
                    for k, v in inputs.items()
                }
                if self._device == "cuda":
                    with torch.amp.autocast("cuda", dtype=torch.float16):
                        outputs = self._bubble_model(**inputs)
                else:
                    outputs = self._bubble_model(**inputs)

                target_sizes = torch.tensor([[img_h, img_w]], device=outputs.logits.device)
                det = self._processor.post_process_object_detection(
                    outputs, threshold=0.05, target_sizes=target_sizes
                )[0]
                for xyxy, score, label in zip(
                    det["boxes"].tolist(),
                    det["scores"].tolist(),
                    det["labels"].tolist(),
                ):
                    x0, y0, x1, y1 = xyxy
                    raw_boxes.append(
                        {
                            "x": x0 / img_w,
                            "y": y0 / img_h,
                            "w": (x1 - x0) / img_w,
                            "h": (y1 - y0) / img_h,
                            "kind": self._id2label.get(int(label), str(label)),
                            "conf": float(score),
                        }
                    )

                yolo_device = 0 if self._device == "cuda" else "cpu"
                panel_results = self._panel_model.predict(
                    source=rgb, verbose=False, device=yolo_device
                )
                for result in panel_results:
                    if result.boxes is None:
                        continue
                    for x0, y0, x1, y1 in result.boxes.xyxy.tolist():
                        panels.append(
                            (
                                x0 / img_w,
                                y0 / img_h,
                                (x1 - x0) / img_w,
                                (y1 - y0) / img_h,
                            )
                        )

        bubble_count = sum(
            1 for b in raw_boxes if b["kind"] == "bubble" and b["conf"] >= 0.35
        )
        if len(panels) <= 1 and bubble_count >= 2:
            panels = [
                (p.x, p.y, p.w, p.h)
                for p in detect_panels_from_image(rgb, direction="rtl")
            ]

        return (raw_boxes, panels)


def get_default_backend(settings: Settings) -> BubbleDetectorBackend:
    """Return a cached RtDetrYoloBackend instance keyed by settings.models_dir."""
    cache_key = settings.models_dir.resolve()
    with _BACKEND_CACHE_LOCK:
        backend = _BACKEND_CACHE.get(cache_key)
        if backend is None:
            backend = RtDetrYoloBackend(settings)
            _BACKEND_CACHE[cache_key] = backend
        return backend


def _maybe_clear_cuda_cache(page_index_1based: int) -> None:
    if page_index_1based % _CACHE_CLEAR_INTERVAL != 0:
        return
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_available():
        torch.cuda.empty_cache()


def detect_page_bubbles(
    image: Image.Image,
    *,
    backend: BubbleDetectorBackend,
    direction: str = "rtl",
    conf_threshold: float = 0.35,
    include_free_text: bool = False,
) -> dict[str, Any]:
    """Run bubble detection on one PIL page under GPU_LOCK, filter, and reorder."""
    with GPU_LOCK:
        raw_boxes, panels = backend.detect(image)

    filtered = filter_and_deduplicate_detections(
        raw_boxes,
        conf_threshold=conf_threshold,
        include_free_text=include_free_text,
    )
    page_w, page_h = image.size
    ordered = reorder_page_bubbles(
        filtered, panels, page_w=page_w, page_h=page_h, direction=direction
    )
    return {
        "w": int(page_w),
        "h": int(page_h),
        "spread": (page_w / max(1, page_h)) >= 1.25,
        "edited": False,
        "bubbles": ordered,
    }


def scan_chapter_bubbles(
    chapter_folder: Path,
    *,
    backend: BubbleDetectorBackend,
    direction: str = "rtl",
    conf_threshold: float = 0.35,
    include_free_text: bool = False,
    scan_mode: str = "rescan_unedited",
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Scan a chapter image folder and atomically write <chapter_folder>/bubbles.json."""
    _validate_scan_mode(scan_mode)
    folder = Path(chapter_folder)
    out_path = folder / "bubbles.json"
    with path_lock(out_path):
        images = list_sorted_images(folder)
        total = len(images)
        existing = load_bubble_map(out_path, expected_pages=total)

    if scan_mode == "missing_only" and existing is not None:
        return {
            "path": str(out_path),
            "source_pages": total,
            "scanned_pages": 0,
            "skipped": True,
            "bubble_map": existing,
        }

    fresh_pages: dict[str, dict[str, Any]] = {}
    scanned_pages = 0
    for idx, img_path in enumerate(images, start=1):
        if cancel_cb is not None and cancel_cb():
            raise ScanCancelledError("Bubble scan cancelled.")
        page_key = str(idx)
        ex_page = existing["pages"].get(page_key) if existing else None
        if scan_mode == "rescan_unedited" and isinstance(ex_page, dict) and bool(ex_page.get("edited")):
            if progress_cb is not None:
                progress_cb(idx, total, f"Kept edited page {idx}/{total}")
            continue

        with path_lock(out_path):
            with Image.open(img_path) as raw_img:
                img = raw_img.convert("RGB")
        fresh_pages[page_key] = detect_page_bubbles(
            img,
            backend=backend,
            direction=direction,
            conf_threshold=conf_threshold,
            include_free_text=include_free_text,
        )
        scanned_pages += 1
        _maybe_clear_cuda_cache(idx)
        if progress_cb is not None:
            progress_cb(idx, total, f"Scanned page {idx}/{total}")

    merged = merge_scan_pages(
        existing,
        fresh_pages,
        source_pages=total,
        direction=direction,
        scan_mode=scan_mode,
        engine=backend.engine_name,
    )
    with path_lock(out_path):
        save_bubble_map_atomic(out_path, merged)
    return {
        "path": str(out_path),
        "source_pages": total,
        "scanned_pages": scanned_pages,
        "skipped": False,
        "bubble_map": merged,
    }


def scan_cbz_file(
    cbz_path: Path,
    *,
    backend: BubbleDetectorBackend,
    direction: str = "rtl",
    conf_threshold: float = 0.35,
    include_free_text: bool = False,
    scan_mode: str = "rescan_unedited",
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Stream-scan a single CBZ page-by-page and atomically write its .bubbles.json sidecar."""
    _validate_scan_mode(scan_mode)
    target = Path(cbz_path)
    sidecar = sidecar_path_for_cbz(target)

    # Fast path: skip opening the CBZ when missing_only finds a valid sidecar,
    # or skip scanning without writing a redundant sidecar when valid embedded bubbles exist.
    if scan_mode == "missing_only":
        with path_lock(target):
            if sidecar.is_file():
                existing_fast = load_bubble_map(sidecar, expected_pages=None)
                if existing_fast is not None:
                    return {
                        "path": str(sidecar),
                        "cbz_path": str(target),
                        "source_pages": existing_fast["source_pages"],
                        "scanned_pages": 0,
                        "skipped": True,
                        "bubble_map": existing_fast,
                    }
            embedded_fast = read_embedded_bubbles_json(target)
            if embedded_fast is not None:
                validated_emb = validate_bubble_map(embedded_fast, expected_pages=None)
                if validated_emb is not None:
                    return {
                        "path": str(target),
                        "cbz_path": str(target),
                        "source_pages": validated_emb["source_pages"],
                        "scanned_pages": 0,
                        "skipped": True,
                        "bubble_map": validated_emb,
                    }

    with path_lock(target):
        entries = list_cbz_image_entries(target)
        total = len(entries)
        existing = load_bubble_map(sidecar, expected_pages=total)
        if existing is None and scan_mode == "rescan_unedited":
            embedded = read_embedded_bubbles_json(target)
            if embedded is not None:
                existing = validate_bubble_map(embedded, expected_pages=total)

    fresh_pages: dict[str, dict[str, Any]] = {}
    scanned_pages = 0
    for idx, entry_name in enumerate(entries, start=1):
        if cancel_cb is not None and cancel_cb():
            raise ScanCancelledError("Bubble scan cancelled.")
        page_key = str(idx)
        ex_page = existing["pages"].get(page_key) if existing else None
        if (
            scan_mode == "rescan_unedited"
            and isinstance(ex_page, dict)
            and bool(ex_page.get("edited"))
        ):
            if progress_cb is not None:
                progress_cb(idx, total, f"Kept edited page {idx}/{total}")
            continue

        with path_lock(target):
            with zipfile.ZipFile(target, "r") as zf:
                img = open_cbz_page_image(zf, entry_name)
        fresh_pages[page_key] = detect_page_bubbles(
            img,
            backend=backend,
            direction=direction,
            conf_threshold=conf_threshold,
            include_free_text=include_free_text,
        )
        scanned_pages += 1
        _maybe_clear_cuda_cache(idx)
        if progress_cb is not None:
            progress_cb(idx, total, f"Scanned page {idx}/{total}")

    merged = merge_scan_pages(
        existing,
        fresh_pages,
        source_pages=total,
        direction=direction,
        scan_mode=scan_mode,
        engine=backend.engine_name,
    )
    with path_lock(target):
        save_bubble_map_atomic(sidecar, merged)
    return {
        "path": str(sidecar),
        "cbz_path": str(target),
        "source_pages": total,
        "scanned_pages": scanned_pages,
        "skipped": False,
        "bubble_map": merged,
    }


def discover_cbz_files(root_dir: Path) -> list[Path]:
    """Recursively list safe `.cbz` files under `root_dir`, skipping symlink escapes."""
    root_resolved = root_dir.resolve()
    cbz_files: list[Path] = []
    for p in root_dir.rglob("*"):
        if p.suffix.lower() != ".cbz":
            continue
        try:
            resolved = p.resolve()
            if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
                continue
        except OSError:
            continue
        cbz_files.append(p)
    cbz_files.sort(key=lambda p: mupdf_natcasecmp_key(str(p)))
    return cbz_files


def scan_cbz_path(
    target: Path,
    *,
    backend: BubbleDetectorBackend,
    direction: str = "rtl",
    conf_threshold: float = 0.35,
    include_free_text: bool = False,
    scan_mode: str | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Scan a single CBZ file or recursively scan a directory of CBZ files."""
    path = Path(target)
    if not path.exists():
        raise FileNotFoundError(f"Target path does not exist: '{path}'")

    if path.is_file():
        mode = _validate_scan_mode(scan_mode or "rescan_unedited")
        res = scan_cbz_file(
            path,
            backend=backend,
            direction=direction,
            conf_threshold=conf_threshold,
            include_free_text=include_free_text,
            scan_mode=mode,
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
        )
        return {
            "target": str(path),
            "scan_mode": mode,
            "total_files": 1,
            "scanned_files": 0 if res["skipped"] else 1,
            "skipped_files": 1 if res["skipped"] else 0,
            "results": [res],
        }

    if not path.is_dir():
        raise FileNotFoundError(f"Target path is neither file nor directory: '{path}'")

    mode = _validate_scan_mode(scan_mode or "missing_only")
    cbz_files = discover_cbz_files(path)
    total_files = len(cbz_files)
    results: list[dict[str, Any]] = []
    scanned_files = 0
    skipped_files = 0

    for file_idx, cbz_file in enumerate(cbz_files, start=1):
        if cancel_cb is not None and cancel_cb():
            raise ScanCancelledError("Bubble scan cancelled.")

        file_progress_cb: Callable[[int, int, str], None] | None = None
        if progress_cb is not None:
            if total_files == 1:
                file_progress_cb = progress_cb
            else:
                def _wrapped_progress(
                    cur: int,
                    tot: int,
                    msg: str,
                    *,
                    _file_idx: int = file_idx,
                    _name: str = cbz_file.name,
                ) -> None:
                    overall_cur = int(((_file_idx - 1) + (cur / max(1, tot))) * 100)
                    progress_cb(
                        overall_cur,
                        total_files * 100,
                        f"[{_file_idx}/{total_files}] {_name}: {msg}",
                    )

                file_progress_cb = _wrapped_progress

        res = scan_cbz_file(
            cbz_file,
            backend=backend,
            direction=direction,
            conf_threshold=conf_threshold,
            include_free_text=include_free_text,
            scan_mode=mode,
            progress_cb=file_progress_cb,
            cancel_cb=cancel_cb,
        )
        results.append(res)
        if res["skipped"]:
            skipped_files += 1
            if progress_cb is not None and total_files > 1:
                progress_cb(
                    file_idx * 100,
                    total_files * 100,
                    f"[{file_idx}/{total_files}] Skipped {cbz_file.name}",
                )
        else:
            scanned_files += 1

    return {
        "target": str(path),
        "scan_mode": mode,
        "total_files": total_files,
        "scanned_files": scanned_files,
        "skipped_files": skipped_files,
        "results": results,
    }
