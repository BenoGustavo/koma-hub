from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from komahub.models import PanelBox


@dataclass
class _Rect:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def w(self) -> int:
        return max(0, self.x1 - self.x0)

    @property
    def h(self) -> int:
        return max(0, self.y1 - self.y0)


def _detect_gutter_is_white(raw: bytes, w: int, h: int) -> bool:
    """Inspect border pixels to determine whether page gutters are light (white) or dark (black)."""
    samples: list[int] = []
    step_x = max(1, w // 40)
    step_y = max(1, h // 40)
    for x in range(0, w, step_x):
        samples.append(raw[x])
        samples.append(raw[(h - 1) * w + x])
    for y in range(0, h, step_y):
        samples.append(raw[y * w])
        samples.append(raw[y * w + (w - 1)])
    if not samples:
        return True
    return (sum(samples) / len(samples)) >= 128


def _is_gutter_px(val: int, white_gutter: bool) -> bool:
    return val >= 232 if white_gutter else val <= 26


def _trim_rect(raw: bytes, w: int, rect: _Rect, white_gutter: bool) -> _Rect:
    x0, y0, x1, y1 = rect.x0, rect.y0, rect.x1, rect.y1

    def row_empty(y: int) -> bool:
        row = raw[y * w + x0 : y * w + x1]
        if not row:
            return True
        g = sum(1 for px in row if _is_gutter_px(px, white_gutter))
        return (g / len(row)) >= 0.985

    def col_empty(x: int) -> bool:
        cnt = y1 - y0
        if cnt <= 0:
            return True
        g = sum(1 for y in range(y0, y1) if _is_gutter_px(raw[y * w + x], white_gutter))
        return (g / cnt) >= 0.985

    while y0 < y1 - 4 and row_empty(y0):
        y0 += 1
    while y1 > y0 + 4 and row_empty(y1 - 1):
        y1 -= 1
    while x0 < x1 - 4 and col_empty(x0):
        x0 += 1
    while x1 > x0 + 4 and col_empty(x1 - 1):
        x1 -= 1
    return _Rect(x0, y0, x1, y1)


def _find_gutter_runs(flags: list[bool], min_run: int) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for i, is_g in enumerate(flags):
        if is_g and start is None:
            start = i
        elif not is_g and start is not None:
            if i - start >= min_run:
                runs.append((start, i))
            start = None
    if start is not None and len(flags) - start >= min_run:
        runs.append((start, len(flags)))
    return runs


def _split_recursive(
    raw: bytes,
    img_w: int,
    img_h: int,
    rect: _Rect,
    white_gutter: bool,
    depth: int = 0,
) -> list[_Rect]:
    rect = _trim_rect(raw, img_w, rect, white_gutter)
    min_panel_w = max(24, int(img_w * 0.14))
    min_panel_h = max(24, int(img_h * 0.11))

    if rect.w < min_panel_w or rect.h < min_panel_h or depth >= 5:
        return [rect] if rect.w >= min_panel_w and rect.h >= min_panel_h else []

    min_gutter = max(3, int(min(img_w, img_h) * 0.012))

    # 1. Try horizontal cuts (preferred first in manga layouts)
    h_flags: list[bool] = []
    for y in range(rect.y0, rect.y1):
        row = raw[y * img_w + rect.x0 : y * img_w + rect.x1]
        gutter_ratio = sum(1 for px in row if _is_gutter_px(px, white_gutter)) / max(1, len(row))
        h_flags.append(gutter_ratio >= 0.94)

    h_runs = [
        (rect.y0 + a, rect.y0 + b)
        for a, b in _find_gutter_runs(h_flags, min_gutter)
        if (rect.y0 + a - rect.y0) >= min_panel_h and (rect.y1 - (rect.y0 + b)) >= min_panel_h
    ]

    if h_runs:
        parts: list[_Rect] = []
        cursor = rect.y0
        for g0, g1 in h_runs:
            sub = _Rect(rect.x0, cursor, rect.x1, g0)
            parts.extend(_split_recursive(raw, img_w, img_h, sub, white_gutter, depth + 1))
            cursor = g1
        tail = _Rect(rect.x0, cursor, rect.x1, rect.y1)
        parts.extend(_split_recursive(raw, img_w, img_h, tail, white_gutter, depth + 1))
        if parts:
            return parts

    # 2. Try vertical cuts
    v_flags: list[bool] = []
    for x in range(rect.x0, rect.x1):
        g_cnt = sum(1 for y in range(rect.y0, rect.y1) if _is_gutter_px(raw[y * img_w + x], white_gutter))
        gutter_ratio = g_cnt / max(1, rect.h)
        v_flags.append(gutter_ratio >= 0.94)

    v_runs = [
        (rect.x0 + a, rect.x0 + b)
        for a, b in _find_gutter_runs(v_flags, min_gutter)
        if (rect.x0 + a - rect.x0) >= min_panel_w and (rect.x1 - (rect.x0 + b)) >= min_panel_w
    ]

    if v_runs:
        parts = []
        cursor = rect.x0
        for g0, g1 in v_runs:
            sub = _Rect(cursor, rect.y0, g0, rect.y1)
            parts.extend(_split_recursive(raw, img_w, img_h, sub, white_gutter, depth + 1))
            cursor = g1
        tail = _Rect(cursor, rect.y0, rect.x1, rect.y1)
        parts.extend(_split_recursive(raw, img_w, img_h, tail, white_gutter, depth + 1))
        if parts:
            return parts

    return [rect]


def _sort_panels(rects: list[_Rect], direction: str = "rtl") -> list[_Rect]:
    """Order panels by horizontal reading rows top-to-bottom, and RTL (or LTR) within each row."""
    if len(rects) <= 1:
        return rects

    # Group panels that overlap significantly vertically into rows
    remaining = sorted(rects, key=lambda r: r.y0)
    rows: list[list[_Rect]] = []

    for r in remaining:
        placed = False
        for row in rows:
            row_top = min(x.y0 for x in row)
            row_bot = max(x.y1 for x in row)
            overlap = min(r.y1, row_bot) - max(r.y0, row_top)
            min_h = min(r.h, row_bot - row_top)
            if min_h > 0 and (overlap / min_h) >= 0.35:
                row.append(r)
                placed = True
                break
        if not placed:
            rows.append([r])

    rows.sort(key=lambda row: min(x.y0 for x in row))
    ordered: list[_Rect] = []
    for row in rows:
        if direction.lower() == "rtl":
            row.sort(key=lambda r: -r.x1)
        else:
            row.sort(key=lambda r: r.x0)
        ordered.extend(row)
    return ordered


def detect_panels_from_image(img: Image.Image, direction: str = "rtl") -> list[PanelBox]:
    """Detect manga/comic panel bounding boxes in normalized [0..1] coordinates."""
    orig_w, orig_h = img.size
    if orig_w < 80 or orig_h < 80:
        return [PanelBox(index=0, x=0.0, y=0.0, w=1.0, h=1.0)]

    scale = min(1.0, 360.0 / max(orig_w, orig_h))
    sw = max(60, int(orig_w * scale))
    sh = max(60, int(orig_h * scale))
    small = img.convert("L").resize((sw, sh), Image.Resampling.BILINEAR)
    raw = small.tobytes()

    white_gutter = _detect_gutter_is_white(raw, sw, sh)
    rects = _split_recursive(raw, sw, sh, _Rect(0, 0, sw, sh), white_gutter)

    if not rects:
        return [PanelBox(index=0, x=0.0, y=0.0, w=1.0, h=1.0)]

    ordered = _sort_panels(rects, direction=direction)
    pad_x = 0.008
    pad_y = 0.006

    boxes: list[PanelBox] = []
    for idx, r in enumerate(ordered):
        nx0 = max(0.0, (r.x0 / sw) - pad_x)
        ny0 = max(0.0, (r.y0 / sh) - pad_y)
        nx1 = min(1.0, (r.x1 / sw) + pad_x)
        ny1 = min(1.0, (r.y1 / sh) + pad_y)
        boxes.append(
            PanelBox(
                index=idx,
                x=round(nx0, 4),
                y=round(ny0, 4),
                w=round(max(0.05, nx1 - nx0), 4),
                h=round(max(0.05, ny1 - ny0), 4),
            )
        )
    return boxes


def detect_panels(image_path: Path, direction: str = "rtl") -> tuple[int, int, list[PanelBox]]:
    with Image.open(image_path) as img:
        w, h = img.size
        boxes = detect_panels_from_image(img, direction=direction)
    return w, h, boxes


def crop_panels(img: Image.Image, direction: str = "rtl") -> list[Image.Image]:
    """Slice a manga page into individual zoomed panel crops (for 6-inch E-Ink Guided Panel export)."""
    boxes = detect_panels_from_image(img, direction=direction)
    if len(boxes) <= 1:
        return [img]
    w, h = img.size
    crops: list[Image.Image] = []
    for b in boxes:
        x0 = max(0, int(b.x * w))
        y0 = max(0, int(b.y * h))
        x1 = min(w, int((b.x + b.w) * w))
        y1 = min(h, int((b.y + b.h) * h))
        if x1 - x0 >= 40 and y1 - y0 >= 40:
            crops.append(img.crop((x0, y0, x1, y1)))
    return crops or [img]
