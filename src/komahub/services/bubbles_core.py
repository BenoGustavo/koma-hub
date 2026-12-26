from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

T = TypeVar("T")

if TYPE_CHECKING:
    from komahub.services.imaging import PageGeometryMeta

SCHEMA_VERSION = 1
EMBEDDED_FILENAME = "KomaBubbles.json"
ENGINE_NAME = "rtdetr-v2+yolo-panels"

_VALID_SCAN_MODES = frozenset({"force", "rescan_unedited", "missing_only"})
_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, list[Any]] = {}


@contextmanager
def path_lock(path: Path) -> Iterator[None]:
    """Acquire a ref-counted per-path lock and evict it once no thread holds or waits on it."""
    key = os.path.normcase(str(Path(path).resolve(strict=False)))
    with _PATH_LOCKS_GUARD:
        entry = _PATH_LOCKS.get(key)
        if entry is None:
            entry = [threading.Lock(), 0]
            _PATH_LOCKS[key] = entry
        entry[1] += 1
        lock: threading.Lock = entry[0]

    acquired = False
    try:
        lock.acquire()
        acquired = True
        yield
    finally:
        if acquired:
            lock.release()
        with _PATH_LOCKS_GUARD:
            entry[1] -= 1
            if entry[1] == 0:
                _PATH_LOCKS.pop(key, None)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_direction(direction: str) -> str:
    return "ltr" if str(direction).lower() == "ltr" else "rtl"


def _clamp_bubble(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        x = float(raw["x"])
        y = float(raw["y"])
        w = float(raw["w"])
        h = float(raw["h"])
        conf = float(raw.get("conf", 1.0))
    except (KeyError, TypeError, ValueError):
        return None

    if not all(math.isfinite(v) for v in (x, y, w, h, conf)):
        return None

    x0 = round(max(0.0, min(1.0, x)), 6)
    y0 = round(max(0.0, min(1.0, y)), 6)
    x1 = round(max(0.0, min(1.0, x + w)), 6)
    y1 = round(max(0.0, min(1.0, y + h)), 6)
    nw = round(x1 - x0, 6)
    nh = round(y1 - y0, 6)
    if nw <= 0.0 or nh <= 0.0:
        return None

    cleaned = dict(raw)
    cleaned["x"] = x0
    cleaned["y"] = y0
    cleaned["w"] = nw
    cleaned["h"] = nh
    cleaned["kind"] = str(raw.get("kind") or "bubble")
    cleaned["conf"] = round(max(0.0, min(1.0, conf)), 6)
    return cleaned


def _intersection_area(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _bubble_rect(box: dict[str, Any]) -> tuple[float, float, float, float]:
    x0 = float(box["x"])
    y0 = float(box["y"])
    return (x0, y0, x0 + float(box["w"]), y0 + float(box["h"]))


def sidecar_path_for_cbz(cbz_path: Path) -> Path:
    """Return the sidecar bubble-map JSON path adjacent to a CBZ file."""
    return Path(cbz_path).with_suffix(".bubbles.json")


def make_empty_bubble_map(
    source_pages: int,
    direction: str = "rtl",
    engine: str = ENGINE_NAME,
) -> dict[str, Any]:
    """Create a new empty KomaBubbles schema v1 payload."""
    return {
        "schema_version": SCHEMA_VERSION,
        "engine": str(engine),
        "direction": _normalize_direction(direction),
        "source_pages": int(source_pages),
        "manually_edited": False,
        "updated_at": _utc_now_iso(),
        "pages": {},
    }


def validate_bubble_map(
    data: Any,
    expected_pages: int | None = None,
) -> dict[str, Any] | None:
    """Validate and clamp a bubble map payload, returning None if incompatible or corrupt."""
    if not isinstance(data, dict):
        return None
    version = data.get("schema_version")
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        return None
    raw_pages = data.get("pages")
    if not isinstance(raw_pages, dict):
        return None

    source_pages = data.get("source_pages")
    if expected_pages is not None:
        if isinstance(source_pages, bool) or not isinstance(source_pages, int) or source_pages != expected_pages:
            return None

    clean_pages: dict[str, dict[str, Any]] = {}
    for page_key, page_val in raw_pages.items():
        if not isinstance(page_val, dict):
            continue
        raw_bubbles = page_val.get("bubbles")
        clamped_bubbles = (
            [cb for b in raw_bubbles if (cb := _clamp_bubble(b)) is not None]
            if isinstance(raw_bubbles, list)
            else []
        )
        page_copy = dict(page_val)
        page_copy["bubbles"] = clamped_bubbles
        clean_pages[str(page_key)] = page_copy

    has_edited_page = any(bool(p.get("edited")) for p in clean_pages.values())
    result = dict(data)
    result["schema_version"] = SCHEMA_VERSION
    result["engine"] = str(data.get("engine") or ENGINE_NAME)
    result["direction"] = _normalize_direction(str(data.get("direction") or "rtl"))
    result["source_pages"] = (
        source_pages
        if isinstance(source_pages, int) and not isinstance(source_pages, bool)
        else len(clean_pages)
    )
    result["manually_edited"] = (
        bool(data["manually_edited"]) if "manually_edited" in data else has_edited_page
    )
    result["pages"] = clean_pages
    return result


def load_bubble_map(
    path: Path,
    expected_pages: int | None = None,
) -> dict[str, Any] | None:
    """Load and validate a bubble map JSON file (tolerating UTF-8 BOM), returning None on error."""
    try:
        raw_text = Path(path).read_text(encoding="utf-8-sig")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return validate_bubble_map(data, expected_pages=expected_pages)


def save_bubble_map_atomic(path: Path, data: dict[str, Any]) -> None:
    """Atomically write a bubble map JSON file using a unique sibling temporary file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(encoded)
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _nms_boxes(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked = sorted(candidates, key=lambda b: float(b["conf"]), reverse=True)
    kept: list[dict[str, Any]] = []
    kept_rects: list[tuple[float, float, float, float]] = []

    for box in ranked:
        rect = _bubble_rect(box)
        area = (rect[2] - rect[0]) * (rect[3] - rect[1])
        suppressed = False
        for krect in kept_rects:
            inter = _intersection_area(rect, krect)
            if inter <= 0.0:
                continue
            karea = (krect[2] - krect[0]) * (krect[3] - krect[1])
            union = area + karea - inter
            min_area = min(area, karea)
            if (union > 0.0 and (inter / union) >= 0.55) or (
                min_area > 0.0 and (inter / min_area) >= 0.80
            ):
                suppressed = True
                break
        if not suppressed:
            kept.append(box)
            kept_rects.append(rect)
    return kept


def filter_and_deduplicate_detections(
    raw_boxes: list[dict[str, Any]],
    *,
    conf_threshold: float = 0.35,
    include_free_text: bool = False,
    orphan_text_pad: float = 0.04,
) -> list[dict[str, Any]]:
    """Filter raw detector boxes, merge text inside bubbles, pad orphan text, and apply NMS."""
    pad = max(0.0, float(orphan_text_pad))
    orphan_conf = max(0.45, float(conf_threshold))

    bubbles: list[dict[str, Any]] = []
    text_bubbles: list[dict[str, Any]] = []
    text_frees: list[dict[str, Any]] = []

    for raw in raw_boxes:
        box = _clamp_bubble(raw)
        if box is None:
            continue
        kind = box["kind"]
        conf = float(box["conf"])
        if kind == "bubble":
            if conf >= conf_threshold:
                bubbles.append(box)
        elif kind == "text_bubble":
            text_bubbles.append(box)
        elif kind == "text_free" and include_free_text:
            area = float(box["w"]) * float(box["h"])
            aspect = float(box["w"]) / float(box["h"])
            if conf >= 0.55 and area >= 0.002 and 0.15 <= aspect <= 6.5:
                text_frees.append(box)

    kept_bubbles = _nms_boxes(bubbles)
    bubble_rects = [_bubble_rect(b) for b in kept_bubbles]

    orphans: list[dict[str, Any]] = []
    for tb in text_bubbles:
        trect = _bubble_rect(tb)
        tarea = float(tb["w"]) * float(tb["h"])
        contained = any(
            tarea > 0.0 and (_intersection_area(trect, brect) / tarea) >= 0.50
            for brect in bubble_rects
        )
        if contained:
            continue
        if float(tb["conf"]) < orphan_conf:
            continue
        padded_raw = dict(tb)
        padded_raw["x"] = float(tb["x"]) - pad
        padded_raw["y"] = float(tb["y"]) - pad
        padded_raw["w"] = float(tb["w"]) + 2.0 * pad
        padded_raw["h"] = float(tb["h"]) + 2.0 * pad
        padded = _clamp_bubble(padded_raw)
        if padded is not None:
            orphans.append(padded)

    return _nms_boxes(kept_bubbles + orphans + text_frees)


def order_rects_in_bands(
    items: list[T],
    rect_of: Callable[[T], tuple[float, float, float, float]] | None = None,
    *,
    is_rtl: bool,
    min_overlap: float = 0.35,
) -> list[T]:
    """Group boxes into horizontal reading rows (>= min_overlap vertical overlap) and sort RTL or LTR."""
    if len(items) <= 1:
        return list(items)

    get_rect = rect_of or (lambda r: r)  # type: ignore[assignment,return-value]
    pairs = [(item, get_rect(item)) for item in items]
    bands: list[list[tuple[T, tuple[float, float, float, float]]]] = []
    for pair in sorted(pairs, key=lambda p: p[1][1]):
        _, rect = pair
        placed = False
        for band in bands:
            band_top = min(r[1] for _, r in band)
            band_bot = max(r[3] for _, r in band)
            overlap = min(rect[3], band_bot) - max(rect[1], band_top)
            min_h = min(rect[3] - rect[1], band_bot - band_top)
            if min_h > 0.0 and (overlap / min_h) >= min_overlap:
                band.append(pair)
                placed = True
                break
        if not placed:
            bands.append([pair])

    bands.sort(key=lambda band: min(r[1] for _, r in band))
    ordered: list[T] = []
    for band in bands:
        if is_rtl:
            band.sort(key=lambda p: (-p[1][2], p[1][1]))
        else:
            band.sort(key=lambda p: (p[1][0], p[1][1]))
        ordered.extend(item for item, _ in band)
    return ordered


def _point_to_box_distance(
    px: float,
    py: float,
    box: tuple[float, float, float, float],
) -> float:
    dx = max(box[0] - px, 0.0, px - box[2])
    dy = max(box[1] - py, 0.0, py - box[3])
    return math.hypot(dx, dy)


def _order_bubbles_in_group(
    group: list[dict[str, Any]],
    is_rtl: bool,
) -> list[dict[str, Any]]:
    if len(group) <= 1:
        return list(group)

    ranked = sorted(
        group,
        key=(
            (lambda b: (-(float(b["x"]) + float(b["w"])), float(b["y"])))
            if is_rtl
            else (lambda b: (float(b["x"]), float(b["y"])))
        ),
    )

    columns: list[list[dict[str, Any]]] = []
    for b in ranked:
        bx0 = float(b["x"])
        bx1 = bx0 + float(b["w"])
        bw = bx1 - bx0
        placed = False
        for col in columns:
            col_x0 = min(float(item["x"]) for item in col)
            col_x1 = max(float(item["x"]) + float(item["w"]) for item in col)
            overlap_x = min(bx1, col_x1) - max(bx0, col_x0)
            min_w = min(bw, col_x1 - col_x0)
            if min_w > 0.0 and (overlap_x / min_w) >= 0.45:
                col.append(b)
                placed = True
                break
        if not placed:
            columns.append([b])

    columns.sort(
        key=(
            (
                lambda col: (
                    -max(float(item["x"]) + float(item["w"]) for item in col),
                    min(float(item["y"]) for item in col),
                )
            )
            if is_rtl
            else (
                lambda col: (
                    min(float(item["x"]) for item in col),
                    min(float(item["y"]) for item in col),
                )
            )
        )
    )

    ordered: list[dict[str, Any]] = []
    for col in columns:
        col.sort(
            key=(
                (lambda b: (float(b["y"]), -(float(b["x"]) + float(b["w"]))))
                if is_rtl
                else (lambda b: (float(b["y"]), float(b["x"])))
            )
        )
        ordered.extend(col)
    return ordered


def _order_half_bubbles(
    half_bubbles: list[dict[str, Any]],
    half_panels: list[tuple[float, float, float, float]],
    is_rtl: bool,
) -> list[dict[str, Any]]:
    if not half_bubbles:
        return []
    if not half_panels:
        return _order_bubbles_in_group(half_bubbles, is_rtl)

    ordered_panels = order_rects_in_bands(half_panels, is_rtl=is_rtl)
    buckets: list[list[dict[str, Any]]] = [[] for _ in ordered_panels]

    for bubble in half_bubbles:
        brect = _bubble_rect(bubble)
        barea = (brect[2] - brect[0]) * (brect[3] - brect[1])
        best_idx = -1
        best_ratio = 0.0
        for idx, prect in enumerate(ordered_panels):
            ratio = (_intersection_area(brect, prect) / barea) if barea > 0.0 else 0.0
            if ratio >= 0.35 and ratio > best_ratio:
                best_ratio = ratio
                best_idx = idx
        if best_idx < 0:
            bcx = (brect[0] + brect[2]) * 0.5
            bcy = (brect[1] + brect[3]) * 0.5
            best_idx = min(
                range(len(ordered_panels)),
                key=lambda idx: _point_to_box_distance(bcx, bcy, ordered_panels[idx]),
            )
        buckets[best_idx].append(bubble)

    ordered: list[dict[str, Any]] = []
    for bucket in buckets:
        if bucket:
            ordered.extend(_order_bubbles_in_group(bucket, is_rtl))
    return ordered


def reorder_page_bubbles(
    bubbles: list[dict[str, Any]],
    panels: list[tuple[float, float, float, float]],
    page_w: int,
    page_h: int,
    direction: str = "rtl",
) -> list[dict[str, Any]]:
    """Order page bubbles using spread splitting, panel row bands, and reading columns."""
    if len(bubbles) <= 1:
        return list(bubbles)

    is_rtl = _normalize_direction(direction) == "rtl"
    norm_panels = [
        (float(x), float(y), float(x) + float(w), float(y) + float(h))
        for x, y, w, h in panels
        if float(w) > 0.0 and float(h) > 0.0
    ]

    is_spread = (page_w / max(1, page_h)) >= 1.25
    if not is_spread:
        return _order_half_bubbles(list(bubbles), norm_panels, is_rtl)

    left_bubbles = [b for b in bubbles if (float(b["x"]) + float(b["w"]) * 0.5) < 0.5]
    right_bubbles = [b for b in bubbles if (float(b["x"]) + float(b["w"]) * 0.5) >= 0.5]
    left_panels = [p for p in norm_panels if (p[0] + p[2]) * 0.5 < 0.5]
    right_panels = [p for p in norm_panels if (p[0] + p[2]) * 0.5 >= 0.5]

    halves = (
        [(right_bubbles, right_panels), (left_bubbles, left_panels)]
        if is_rtl
        else [(left_bubbles, left_panels), (right_bubbles, right_panels)]
    )

    ordered: list[dict[str, Any]] = []
    for hb, hp in halves:
        ordered.extend(_order_half_bubbles(hb, hp, is_rtl))
    return ordered


def _page_sort_key(key: str) -> tuple[int, int | str]:
    return (0, int(key)) if key.isdigit() else (1, key)


def merge_scan_pages(
    existing: dict[str, Any] | None,
    fresh_pages: dict[str, dict[str, Any]],
    *,
    source_pages: int,
    direction: str,
    scan_mode: str,
    engine: str = ENGINE_NAME,
) -> dict[str, Any]:
    """Merge freshly scanned pages with an existing bubble map according to scan_mode."""
    if scan_mode not in _VALID_SCAN_MODES:
        raise ValueError(f"Unsupported scan_mode: {scan_mode!r}")

    existing_pages: dict[str, Any] = (
        existing["pages"]
        if isinstance(existing, dict) and isinstance(existing.get("pages"), dict)
        else {}
    )

    merged_pages: dict[str, dict[str, Any]] = {}
    all_keys = sorted(
        set(existing_pages.keys()) | set(fresh_pages.keys()),
        key=_page_sort_key,
    )

    for key in all_keys:
        ex_page = existing_pages.get(key)
        fr_page = fresh_pages.get(key)
        if scan_mode == "force":
            chosen = fr_page
        elif scan_mode == "missing_only":
            chosen = ex_page if isinstance(ex_page, dict) else fr_page
        else:  # rescan_unedited
            if isinstance(ex_page, dict) and bool(ex_page.get("edited")):
                chosen = ex_page
            else:
                chosen = fr_page if isinstance(fr_page, dict) else ex_page
        if isinstance(chosen, dict):
            merged_pages[str(key)] = copy.deepcopy(chosen)

    result = make_empty_bubble_map(
        source_pages=source_pages,
        direction=direction,
        engine=engine,
    )
    result["pages"] = merged_pages
    result["manually_edited"] = any(bool(p.get("edited")) for p in merged_pages.values())
    return result


def _rotate_box_cw(
    x: float,
    y: float,
    w: float,
    h: float,
    degrees_mod: int,
) -> tuple[float, float, float, float]:
    if degrees_mod == 90:
        return (1.0 - y - h, x, h, w)
    if degrees_mod == 180:
        return (1.0 - x - w, 1.0 - y - h, w, h)
    if degrees_mod == 270:
        return (y, 1.0 - x - w, h, w)
    return (x, y, w, h)


def transform_bubbles_for_page(
    bubbles: list[dict[str, Any]],
    meta: PageGeometryMeta,
) -> list[dict[str, Any]] | None:
    """Project normalized bubbles through page crop/spread/rotation; return None if unprojectable."""
    if meta.split_kind in ("panel_split", "webtoon_slice"):
        return None

    cx0, cy0, cx1, cy1 = meta.crop_box
    cw = max(1e-6, cx1 - cx0)
    ch = max(1e-6, cy1 - cy0)

    projected: list[dict[str, Any]] = []
    for raw in bubbles:
        if not isinstance(raw, dict):
            continue
        try:
            x = float(raw["x"])
            y = float(raw["y"])
            w = float(raw["w"])
            h = float(raw["h"])
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in (x, y, w, h)):
            continue

        nx0 = max(0.0, min(1.0, (x - cx0) / cw))
        ny0 = max(0.0, min(1.0, (y - cy0) / ch))
        nx1 = max(0.0, min(1.0, (x + w - cx0) / cw))
        ny1 = max(0.0, min(1.0, (y + h - cy0) / ch))
        if (nx1 - nx0) < 0.01 or (ny1 - ny0) < 0.01:
            continue

        if meta.split_kind == "spread_right":
            nx0 = max(0.0, min(1.0, (nx0 - 0.5) * 2.0))
            nx1 = max(0.0, min(1.0, (nx1 - 0.5) * 2.0))
            if (nx1 - nx0) < 0.01:
                continue
        elif meta.split_kind == "spread_left":
            nx0 = max(0.0, min(1.0, nx0 * 2.0))
            nx1 = max(0.0, min(1.0, nx1 * 2.0))
            if (nx1 - nx0) < 0.01:
                continue

        bx, by, bw, bh = nx0, ny0, nx1 - nx0, ny1 - ny0
        if meta.rotated_cw_90:
            bx, by, bw, bh = _rotate_box_cw(bx, by, bw, bh, 90)

        updated = dict(raw)
        updated["x"] = bx
        updated["y"] = by
        updated["w"] = bw
        updated["h"] = bh
        clamped = _clamp_bubble(updated)
        if clamped is not None:
            projected.append(clamped)

    return projected


def sync_chapter_bubbles_on_reorder(chapter_folder: Path, new_order: list[int]) -> None:
    """Remap 1-indexed chapter bubbles.json page keys after a page reorder."""
    path = Path(chapter_folder) / "bubbles.json"
    if not path.exists():
        return
    data = load_bubble_map(path)
    if data is None:
        return

    old_pages = data.get("pages", {})
    new_pages: dict[str, dict[str, Any]] = {}
    for new_idx, old_idx in enumerate(new_order):
        old_key = str(old_idx + 1)
        if old_key in old_pages:
            new_pages[str(new_idx + 1)] = copy.deepcopy(old_pages[old_key])

    data["pages"] = new_pages
    data["source_pages"] = len(new_order)
    data["manually_edited"] = any(bool(p.get("edited")) for p in new_pages.values())
    data["updated_at"] = _utc_now_iso()
    save_bubble_map_atomic(path, data)


def sync_chapter_bubbles_on_delete(chapter_folder: Path, deleted_indices: set[int]) -> None:
    """Shift 1-indexed chapter bubbles.json page keys and decrement source_pages after deletion."""
    path = Path(chapter_folder) / "bubbles.json"
    if not path.exists():
        return
    data = load_bubble_map(path)
    if data is None:
        return

    old_pages = data.get("pages", {})
    old_count = int(data.get("source_pages", 0))
    max_key = max((int(k) for k in old_pages if k.isdigit()), default=0)
    total_before = max(old_count, max_key)

    new_pages: dict[str, dict[str, Any]] = {}
    new_idx = 0
    for old_idx in range(total_before):
        if old_idx in deleted_indices:
            continue
        old_key = str(old_idx + 1)
        if old_key in old_pages:
            new_pages[str(new_idx + 1)] = copy.deepcopy(old_pages[old_key])
        new_idx += 1

    data["pages"] = new_pages
    data["source_pages"] = new_idx
    data["manually_edited"] = any(bool(p.get("edited")) for p in new_pages.values())
    data["updated_at"] = _utc_now_iso()
    save_bubble_map_atomic(path, data)


def sync_chapter_bubbles_on_rotate(chapter_folder: Path, page_index: int, degrees: int) -> None:
    """Rotate normalized bubbles clockwise on one chapter page (90/180/270 deg)."""
    path = Path(chapter_folder) / "bubbles.json"
    if not path.exists():
        return
    deg = degrees % 360
    if deg not in (90, 180, 270):
        return
    data = load_bubble_map(path)
    if data is None:
        return

    page_key = str(page_index + 1)
    page = data.get("pages", {}).get(page_key)
    if not isinstance(page, dict):
        return

    rotated_bubbles: list[dict[str, Any]] = []
    for raw in page.get("bubbles", []):
        if not isinstance(raw, dict):
            continue
        try:
            x = float(raw["x"])
            y = float(raw["y"])
            w = float(raw["w"])
            h = float(raw["h"])
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in (x, y, w, h)):
            continue
        nx, ny, nw, nh = _rotate_box_cw(x, y, w, h, deg)
        updated = dict(raw)
        updated["x"] = nx
        updated["y"] = ny
        updated["w"] = nw
        updated["h"] = nh
        clamped = _clamp_bubble(updated)
        if clamped is not None:
            rotated_bubbles.append(clamped)

    page["bubbles"] = rotated_bubbles
    if deg in (90, 270) and "w" in page and "h" in page:
        page["w"], page["h"] = page["h"], page["w"]
        if isinstance(page["w"], (int, float)) and isinstance(page["h"], (int, float)) and page["h"] > 0:
            page["spread"] = (page["w"] / page["h"]) >= 1.25

    data["updated_at"] = _utc_now_iso()
    save_bubble_map_atomic(path, data)
