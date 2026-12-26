from __future__ import annotations

import base64
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps

from komahub.db import Database
from komahub.models import (
    DevicePreset,
    DevicePresetId,
    ImageEncoding,
    OutputFormat,
    ReadingDirection,
    SpreadMode,
)
from komahub.services.panels import crop_panels

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}

PRESETS: dict[str, DevicePreset] = {
    DevicePresetId.KOREADER.value: DevicePreset(
        id=DevicePresetId.KOREADER.value,
        name="KOReader (E-Ink Otimizado)",
        description="1264x1680, Auto-Levels + Anti-Moiré, corte branco/preto e CBZ com ComicInfo.xml.",
        target_width=1264,
        target_height=1680,
        grayscale=True,
        preserve_color_pages=False,
        eink_4bit=False,
        dither=False,
        auto_levels=True,
        anti_moire=True,
        contrast=1.06,
        gamma=1.04,
        auto_crop=True,
        crop_black_borders=True,
        crop_threshold=244,
        remove_blank_pages=False,
        slice_webtoon=True,
        image_encoding=ImageEncoding.WEBP,
        quality=88,
        default_output_format=OutputFormat.CBZ,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.KEEP,
    ),
    DevicePresetId.KINDLE_PW.value: DevicePreset(
        id=DevicePresetId.KINDLE_PW.value,
        name="Kindle Paperwhite / Scribe",
        description="1236x1648, 16 tons E-Ink + Auto-Levels, EPUB 3 RTL e limite automático 180 MB (Send to Kindle).",
        target_width=1236,
        target_height=1648,
        grayscale=True,
        eink_4bit=True,
        dither=True,
        auto_levels=True,
        anti_moire=True,
        contrast=1.12,
        gamma=1.08,
        auto_crop=True,
        crop_black_borders=True,
        crop_threshold=244,
        slice_webtoon=True,
        image_encoding=ImageEncoding.JPEG,
        quality=85,
        default_output_format=OutputFormat.EPUB,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.SPLIT_RTL,
        max_size_mb=180.0,
    ),
    DevicePresetId.KINDLE_COLORSOFT.value: DevicePreset(
        id=DevicePresetId.KINDLE_COLORSOFT.value,
        name="Kindle Colorsoft (Color E-Ink)",
        description="1264x1680, Preservação Inteligente de Cor (capas em cor + P&B sem arco-íris), EPUB RTL <= 180 MB.",
        target_width=1264,
        target_height=1680,
        grayscale=True,
        preserve_color_pages=True,
        eink_4bit=False,
        dither=False,
        auto_levels=True,
        anti_moire=True,
        contrast=1.08,
        gamma=1.04,
        auto_crop=True,
        crop_black_borders=True,
        crop_threshold=244,
        slice_webtoon=True,
        image_encoding=ImageEncoding.JPEG,
        quality=86,
        default_output_format=OutputFormat.EPUB,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.SPLIT_RTL,
        max_size_mb=180.0,
    ),
    DevicePresetId.KOBO_LIBRA.value: DevicePreset(
        id=DevicePresetId.KOBO_LIBRA.value,
        name="Kobo Libra / Clara (P&B KEPUB)",
        description="1264x1680, 16 tons E-Ink em PNG compacto, Auto-Levels e .kepub.epub nativo para motor Nickel.",
        target_width=1264,
        target_height=1680,
        grayscale=True,
        eink_4bit=True,
        dither=True,
        auto_levels=True,
        anti_moire=True,
        contrast=1.08,
        gamma=1.05,
        auto_crop=True,
        crop_black_borders=True,
        crop_threshold=244,
        slice_webtoon=True,
        image_encoding=ImageEncoding.PNG,
        quality=90,
        default_output_format=OutputFormat.KEPUB,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.KEEP,
    ),
    DevicePresetId.KOBO_COLOUR.value: DevicePreset(
        id=DevicePresetId.KOBO_COLOUR.value,
        name="Kobo Libra Colour (Kaleido 3)",
        description="1264x1680, Smart Color + Anti-Rainbow Kaleido 3 + .kepub.epub nativo ultrarrápido.",
        target_width=1264,
        target_height=1680,
        grayscale=True,
        preserve_color_pages=True,
        eink_4bit=False,
        dither=False,
        auto_levels=True,
        anti_moire=True,
        contrast=1.08,
        gamma=1.04,
        auto_crop=True,
        crop_black_borders=True,
        crop_threshold=244,
        slice_webtoon=True,
        image_encoding=ImageEncoding.JPEG,
        quality=88,
        default_output_format=OutputFormat.KEPUB,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.KEEP,
    ),
    DevicePresetId.TABLET.value: DevicePreset(
        id=DevicePresetId.TABLET.value,
        name="Tablet / iPad (Colorido HD)",
        description="1600x2560, preserva cores, auto-crop suave e WebP de alta fidelidade.",
        target_width=1600,
        target_height=2560,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        auto_crop=True,
        crop_black_borders=False,
        crop_threshold=248,
        slice_webtoon=False,
        image_encoding=ImageEncoding.WEBP,
        quality=90,
        default_output_format=OutputFormat.CBZ,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.KEEP,
    ),
    DevicePresetId.MOBILE.value: DevicePreset(
        id=DevicePresetId.MOBILE.value,
        name="Celular (Tela Vertical)",
        description="1080x2400, preserva cores, divide páginas duplas em RTL e WebP compacto.",
        target_width=1080,
        target_height=2400,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        auto_crop=True,
        crop_black_borders=False,
        crop_threshold=246,
        slice_webtoon=False,
        image_encoding=ImageEncoding.WEBP,
        quality=84,
        default_output_format=OutputFormat.CBZ,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.SPLIT_RTL,
    ),
    DevicePresetId.ORIGINAL.value: DevicePreset(
        id=DevicePresetId.ORIGINAL.value,
        name="Original (Sem Perdas / Mestre)",
        description="Mantém resolução e cores originais sem cortes, empacotado em PNG sem perdas.",
        target_width=None,
        target_height=None,
        grayscale=False,
        contrast=1.0,
        gamma=1.0,
        auto_crop=False,
        crop_black_borders=False,
        crop_threshold=245,
        slice_webtoon=False,
        image_encoding=ImageEncoding.PNG,
        quality=95,
        default_output_format=OutputFormat.CBZ,
        reading_direction=ReadingDirection.RTL,
        spread_mode=SpreadMode.KEEP,
    ),
}


def get_preset(preset_id: DevicePresetId | str, db: Database | None = None) -> DevicePreset:
    key = preset_id.value if isinstance(preset_id, DevicePresetId) else str(preset_id)
    if key in PRESETS:
        return PRESETS[key]
    if db is not None:
        custom = db.get_custom_preset(key)
        if custom:
            return DevicePreset(**custom)
    raise ValueError(f"Preset '{key}' não encontrado.")


def list_presets(db: Database | None = None) -> list[DevicePreset]:
    items = list(PRESETS.values())
    if db is not None:
        for cfg in db.list_custom_presets():
            try:
                items.append(DevicePreset(**cfg))
            except Exception:
                continue
    return items


_NUM_TOKEN_RE = re.compile(r"(\d+)")


def natural_sort_key(value: str | Path) -> list[int | str]:
    text = value.name if isinstance(value, Path) else str(value)
    parts = _NUM_TOKEN_RE.split(text.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def is_image_file(path: Path | str) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTENSIONS


def list_sorted_images(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and is_image_file(p)]
    files.sort(key=natural_sort_key)
    return files


def normalize_image_mode(img: Image.Image) -> Image.Image:
    """Apply EXIF orientation and flatten alpha onto white background."""
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        return background
    if img.mode not in ("RGB", "L"):
        return img.convert("RGB")
    return img


def is_color_page(img: Image.Image, sat_threshold: int = 48, min_ratio: float = 0.012) -> bool:
    """
    Detect whether a page contains intentional color artwork (covers, color spreads)
    vs monochrome/slightly yellowed B&W manga pages.
    """
    if img.mode == "L":
        return False
    small = img.convert("RGB").resize((160, 220), Image.Resampling.BILINEAR)
    hsv = small.convert("HSV").tobytes()
    total = 160 * 220
    colorful = 0
    for i in range(0, len(hsv), 3):
        s = hsv[i + 1]
        v = hsv[i + 2]
        if s >= sat_threshold and 28 <= v <= 242:
            colorful += 1
    return (colorful / total) >= min_ratio


def is_blank_page(img: Image.Image) -> bool:
    """Detect nearly empty all-white or all-black scanner sheets."""
    small = img.convert("L").resize((120, 160), Image.Resampling.BILINEAR)
    raw = small.tobytes()
    total = len(raw)
    white = sum(1 for px in raw if px >= 247)
    black = sum(1 for px in raw if px <= 10)
    return (white / total) >= 0.993 or (black / total) >= 0.993


def apply_auto_levels(img: Image.Image, black_clip_pct: float = 0.015, white_clip_pct: float = 0.02) -> Image.Image:
    """
    Stretch dark/washed-out black points to true 0 and yellowed/gray paper to true 255
    while guarding against crushing bright pages or blowing out dark pages.
    """
    gray = img.convert("L")
    hist = gray.histogram()
    total = sum(hist)
    if total == 0:
        return img

    low_target = total * black_clip_pct
    high_target = total * (1.0 - white_clip_pct)

    acc = 0
    black_pt = 0
    for i, cnt in enumerate(hist):
        acc += cnt
        if acc >= low_target:
            black_pt = i
            break

    acc = 0
    white_pt = 255
    for i, cnt in enumerate(hist):
        acc += cnt
        if acc >= high_target:
            white_pt = i
            break

    # Safety clamps so night scenes aren't blown out and bright minimalist art isn't darkened
    black_pt = min(black_pt, 68)
    white_pt = max(white_pt, 192)
    if white_pt - black_pt < 80 or (black_pt <= 2 and white_pt >= 253):
        return img

    span = float(white_pt - black_pt)
    lut = [
        0 if i <= black_pt else (255 if i >= white_pt else int(((i - black_pt) / span) * 255.0 + 0.5))
        for i in range(256)
    ]
    if img.mode == "L":
        return img.point(lut)
    if img.mode == "RGB":
        return img.point(lut * 3)
    return img


@dataclass
class PageGeometryMeta:
    """Normalized page crop/split/rotation metadata emitted alongside processed images."""

    crop_box: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    split_kind: str = "none"  # "none"|"spread_right"|"spread_left"|"panel_split"|"webtoon_slice"
    rotated_cw_90: bool = False


def _trim_black_scanner_borders_with_box(
    img: Image.Image,
    dark_threshold: int = 28,
    max_ratio: float = 0.14,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Trim uniform dark/black outer scanner margins and return (image, pixel_crop_box)."""
    gray = img.convert("L")
    w, h = gray.size
    full_box = (0, 0, w, h)
    if w < 100 or h < 100:
        return img, full_box

    raw = gray.tobytes()
    max_y = int(h * max_ratio)
    max_x = int(w * max_ratio)
    step_x = max(1, w // 200)
    step_y = max(1, h // 200)

    def row_is_dark(y: int) -> bool:
        row = raw[y * w : (y + 1) * w : step_x]
        return (sum(row) / len(row)) < dark_threshold and (max(row) - min(row)) < 48

    def col_is_dark(x: int) -> bool:
        col = raw[x::w][::step_y]
        return (sum(col) / len(col)) < dark_threshold and (max(col) - min(col)) < 48

    top = 0
    while top < max_y and row_is_dark(top):
        top += 1
    bottom = h
    while (h - bottom) < max_y and bottom > top + 20 and row_is_dark(bottom - 1):
        bottom -= 1
    left = 0
    while left < max_x and col_is_dark(left):
        left += 1
    right = w
    while (w - right) < max_x and right > left + 20 and col_is_dark(right - 1):
        right -= 1

    if top == 0 and left == 0 and bottom == h and right == w:
        return img, full_box

    if top > 0:
        top = min(bottom - 10, top + 2)
    if bottom < h:
        bottom = max(top + 10, bottom - 2)
    if left > 0:
        left = min(right - 10, left + 2)
    if right < w:
        right = max(left + 10, right - 2)

    if (right - left) < w * 0.5 or (bottom - top) < h * 0.5:
        return img, full_box
    return img.crop((left, top, right, bottom)), (left, top, right, bottom)


def trim_black_scanner_borders(img: Image.Image, dark_threshold: int = 28, max_ratio: float = 0.14) -> Image.Image:
    """Pixel-exact trim of uniform dark/black outer scanner margins without clipping full-bleed dark art."""
    return _trim_black_scanner_borders_with_box(img, dark_threshold=dark_threshold, max_ratio=max_ratio)[0]


def _auto_crop_margins_with_box(
    img: Image.Image,
    threshold: int = 245,
    pad: int = 6,
    crop_black_borders: bool = False,
) -> tuple[Image.Image, tuple[float, float, float, float]]:
    """Trim uniform near-white (and optionally dark scanner) margins and return (image, normalized_crop_box)."""
    orig_w, orig_h = img.size
    if crop_black_borders:
        work, (left1, top1, right1, bottom1) = _trim_black_scanner_borders_with_box(img)
    else:
        work = img
        left1, top1, right1, bottom1 = 0, 0, orig_w, orig_h

    width, height = work.size
    left2, top2, right2, bottom2 = 0, 0, width, height

    gray = work.convert("L")
    mask = gray.point(lambda px: 255 if px < threshold else 0)
    bbox = mask.getbbox()
    if bbox:
        bl, bt, br, bb = bbox
        crop_w = br - bl
        crop_h = bb - bt
        if crop_w >= width * 0.15 and crop_h >= height * 0.15:
            cand_l = max(0, bl - pad)
            cand_t = max(0, bt - pad)
            cand_r = min(width, br + pad)
            cand_b = min(height, bb + pad)
            if cand_l != 0 or cand_t != 0 or cand_r != width or cand_b != height:
                left2, top2, right2, bottom2 = cand_l, cand_t, cand_r, cand_b
                work = work.crop((left2, top2, right2, bottom2))

    inv_w = float(max(1, orig_w))
    inv_h = float(max(1, orig_h))
    crop_box = (
        (left1 + left2) / inv_w,
        (top1 + top2) / inv_h,
        (left1 + right2) / inv_w,
        (top1 + bottom2) / inv_h,
    )
    return work, crop_box


def auto_crop_margins(
    img: Image.Image,
    threshold: int = 245,
    pad: int = 6,
    crop_black_borders: bool = False,
) -> Image.Image:
    """Trim uniform near-white (and optionally dark scanner) margins while preserving safe padding."""
    return _auto_crop_margins_with_box(
        img,
        threshold=threshold,
        pad=pad,
        crop_black_borders=crop_black_borders,
    )[0]


def slice_webtoon_smart(
    img: Image.Image,
    target_aspect: float = 1.38,
    min_tall_ratio: float = 2.4,
) -> list[Image.Image]:
    """
    Gutter-aware smart slicer for tall vertical webtoon/manhwa strips.
    Scans horizontal rows near the ideal page height to find uniform solid gutters
    between panels so speech bubbles and artwork are never sliced in half.
    """
    width, height = img.size
    if height <= width * min_tall_ratio:
        return [img]

    target_h = max(300, int(width * target_aspect))

    sample_w = min(width, 160)
    small = img.convert("L").resize((sample_w, height), Image.Resampling.BILINEAR)
    raw = small.tobytes()

    def row_range(y: int) -> int:
        row = raw[y * sample_w : (y + 1) * sample_w]
        return max(row) - min(row)

    slices: list[Image.Image] = []
    y = 0
    while y < height:
        remaining = height - y
        if remaining <= int(target_h * 1.2):
            slices.append(img.crop((0, y, width, height)))
            break

        ideal_cut = y + target_h
        search_start = max(y + int(target_h * 0.62), y + 120)
        search_end = min(height - 80, y + int(target_h * 1.18))

        best_cut = ideal_cut
        best_score = float("inf")

        for r in range(search_start, search_end, 2):
            rng = row_range(r)
            neighbor_rng = row_range(max(0, r - 3)) + row_range(min(height - 1, r + 3))
            dist_penalty = abs(r - ideal_cut) / max(1.0, target_h) * 25.0
            score = rng * 2.0 + neighbor_rng * 0.7 + dist_penalty
            if score < best_score:
                best_score = score
                best_cut = r

        if best_cut <= y + 40:
            best_cut = min(height, ideal_cut)

        slices.append(img.crop((0, y, width, best_cut)))
        y = best_cut

    return slices


def handle_spread(img: Image.Image, mode: SpreadMode) -> list[Image.Image]:
    """Detect double-page spreads (width > height * 1.15) and split or rotate if requested."""
    width, height = img.size
    is_spread = width > height * 1.15
    if not is_spread or mode == SpreadMode.KEEP:
        return [img]

    if mode == SpreadMode.ROTATE:
        return [img.rotate(-90, expand=True)]

    mid = width // 2
    left_half = img.crop((0, 0, mid, height))
    right_half = img.crop((mid, 0, width, height))
    if mode == SpreadMode.SPLIT_RTL:
        return [right_half, left_half]
    if mode == SpreadMode.SPLIT_LTR:
        return [left_half, right_half]
    return [img]


def _make_eink_16_palette_image() -> Image.Image:
    pal_img = Image.new("P", (1, 1))
    palette: list[int] = []
    for level in range(16):
        val = int(round(level * 255 / 15))
        palette.extend([val, val, val])
    palette.extend([0] * (768 - len(palette)))
    pal_img.putpalette(palette)
    return pal_img


_EINK_16_PALETTE = _make_eink_16_palette_image()


def quantize_eink_4bit(img: Image.Image, dither: bool = True) -> Image.Image:
    """Quantize grayscale image to the exact 16 gray levels of Carta E-Ink displays."""
    if dither:
        rgb = img.convert("RGB")
        return rgb.quantize(palette=_EINK_16_PALETTE, dither=Image.Dither.FLOYDSTEINBERG)
    gray = img.convert("L")
    lut = [int(round(round((i / 255.0) * 15) * (255.0 / 15.0))) for i in range(256)]
    return gray.point(lut)


def apply_eink_enhancement(
    img: Image.Image,
    grayscale: bool = False,
    preserve_color_pages: bool = False,
    contrast: float = 1.0,
    gamma: float = 1.0,
    auto_levels: bool = False,
    eink_4bit: bool = False,
    dither: bool = False,
) -> tuple[Image.Image, bool]:
    """
    Apply grayscale/Smart-Color, Auto-Levels, Gamma, Contrast, and optional 4-bit E-Ink quantization.
    Returns (processed_image, preserved_as_color_flag).
    """
    keep_color = False
    if preserve_color_pages and is_color_page(img):
        keep_color = True
        out = img.convert("RGB")
    else:
        out = img.convert("L") if (grayscale or eink_4bit) else img

    if auto_levels:
        out = apply_auto_levels(out)

    if abs(gamma - 1.0) > 1e-3:
        lut = [min(255, max(0, int(((i / 255.0) ** gamma) * 255.0 + 0.5))) for i in range(256)]
        if out.mode == "L":
            out = out.point(lut)
        elif out.mode == "RGB":
            out = out.point(lut * 3)

    if abs(contrast - 1.0) > 1e-3:
        out = ImageEnhance.Contrast(out).enhance(contrast)

    if eink_4bit and not keep_color:
        out = quantize_eink_4bit(out, dither=dither)

    return out, keep_color


def resize_fit(
    img: Image.Image,
    max_width: int | None,
    max_height: int | None,
    anti_moire: bool = False,
) -> Image.Image:
    if not max_width and not max_height:
        return img
    width, height = img.size
    target_w = max_width or width
    target_h = max_height or height
    if width <= target_w and height <= target_h:
        return img

    ratio = min(target_w / width, target_h / height)
    new_size = (max(1, int(width * ratio)), max(1, int(height * ratio)))

    work = img
    if anti_moire and ratio < 0.92:
        # Gentle low-pass pre-filter suppresses halftone screentone moiré & Kaleido 3 rainbow aliasing
        blur_radius = min(1.2, max(0.45, (1.0 / max(0.25, ratio)) * 0.35))
        work = work.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    resized = work.resize(new_size, Image.Resampling.LANCZOS)

    if anti_moire and ratio < 0.92:
        resized = resized.filter(ImageFilter.UnsharpMask(radius=1.0, percent=75, threshold=4))

    return resized


def encode_image(
    img: Image.Image,
    encoding: ImageEncoding,
    quality: int = 88,
) -> tuple[bytes, str, str]:
    """Encode PIL Image into (bytes, extension_without_dot, mime_type)."""
    buf = io.BytesIO()
    if encoding == ImageEncoding.PNG:
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), "png", "image/png"
    if encoding == ImageEncoding.WEBP:
        save_img = img.convert("L") if img.mode == "P" else (img if img.mode in ("RGB", "L") else img.convert("RGB"))
        save_img.save(buf, format="WEBP", quality=quality, method=4)
        return buf.getvalue(), "webp", "image/webp"
    save_img = img.convert("L") if img.mode == "P" else (img if img.mode in ("RGB", "L") else img.convert("RGB"))
    save_img.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue(), "jpg", "image/jpeg"


def process_page_image_with_meta(
    source_path: Path,
    *,
    auto_crop: bool,
    crop_threshold: int,
    spread_mode: SpreadMode,
    grayscale: bool,
    contrast: float,
    gamma: float,
    max_width: int | None,
    max_height: int | None,
    crop_black_borders: bool = False,
    preserve_color_pages: bool = False,
    eink_4bit: bool = False,
    dither: bool = False,
    auto_levels: bool = False,
    anti_moire: bool = False,
    remove_blank_pages: bool = False,
    slice_webtoon: bool = False,
    panel_split: bool = False,
    reading_direction: ReadingDirection = ReadingDirection.RTL,
) -> list[tuple[Image.Image, PageGeometryMeta]]:
    """Full per-page processing pipeline returning (PIL image, PageGeometryMeta) pairs."""
    with Image.open(source_path) as raw:
        img = normalize_image_mode(raw)
        if remove_blank_pages and is_blank_page(img):
            return []

        crop_box: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
        if auto_crop:
            img, crop_box = _auto_crop_margins_with_box(
                img,
                threshold=crop_threshold,
                crop_black_borders=crop_black_borders,
            )

        if slice_webtoon:
            aspect = (max_height / max_width) if (max_width and max_height) else 1.38
            aspect = min(1.85, max(1.15, aspect))
            chunks = slice_webtoon_smart(img, target_aspect=aspect)
        else:
            chunks = [img]

        is_webtoon_sliced = len(chunks) > 1
        base_split = "webtoon_slice" if is_webtoon_sliced else "none"

        pages: list[tuple[Image.Image, PageGeometryMeta]] = []
        for chunk in chunks:
            is_spread = chunk.width > chunk.height * 1.15
            spread_imgs = handle_spread(chunk, spread_mode)
            if not is_spread or spread_mode == SpreadMode.KEEP:
                pages.append(
                    (
                        spread_imgs[0],
                        PageGeometryMeta(crop_box=crop_box, split_kind=base_split, rotated_cw_90=False),
                    )
                )
            elif spread_mode == SpreadMode.ROTATE:
                pages.append(
                    (
                        spread_imgs[0],
                        PageGeometryMeta(crop_box=crop_box, split_kind=base_split, rotated_cw_90=True),
                    )
                )
            elif spread_mode == SpreadMode.SPLIT_RTL:
                right_kind = "webtoon_slice" if is_webtoon_sliced else "spread_right"
                left_kind = "webtoon_slice" if is_webtoon_sliced else "spread_left"
                pages.append(
                    (
                        spread_imgs[0],
                        PageGeometryMeta(crop_box=crop_box, split_kind=right_kind, rotated_cw_90=False),
                    )
                )
                pages.append(
                    (
                        spread_imgs[1],
                        PageGeometryMeta(crop_box=crop_box, split_kind=left_kind, rotated_cw_90=False),
                    )
                )
            elif spread_mode == SpreadMode.SPLIT_LTR:
                left_kind = "webtoon_slice" if is_webtoon_sliced else "spread_left"
                right_kind = "webtoon_slice" if is_webtoon_sliced else "spread_right"
                pages.append(
                    (
                        spread_imgs[0],
                        PageGeometryMeta(crop_box=crop_box, split_kind=left_kind, rotated_cw_90=False),
                    )
                )
                pages.append(
                    (
                        spread_imgs[1],
                        PageGeometryMeta(crop_box=crop_box, split_kind=right_kind, rotated_cw_90=False),
                    )
                )
            else:
                for sp in spread_imgs:
                    pages.append(
                        (
                            sp,
                            PageGeometryMeta(crop_box=crop_box, split_kind=base_split, rotated_cw_90=False),
                        )
                    )

        if panel_split:
            panel_pages: list[tuple[Image.Image, PageGeometryMeta]] = []
            for p, meta in pages:
                cropped_panels = crop_panels(p, direction=reading_direction.value)
                if len(cropped_panels) > 1 or cropped_panels[0] is not p:
                    panel_kind = "webtoon_slice" if meta.split_kind == "webtoon_slice" else "panel_split"
                    for cp in cropped_panels:
                        panel_pages.append(
                            (
                                cp,
                                PageGeometryMeta(
                                    crop_box=meta.crop_box,
                                    split_kind=panel_kind,
                                    rotated_cw_90=meta.rotated_cw_90,
                                ),
                            )
                        )
                else:
                    panel_pages.append((cropped_panels[0], meta))
            pages = panel_pages

        processed: list[tuple[Image.Image, PageGeometryMeta]] = []
        for page, meta in pages:
            p = resize_fit(page, max_width=max_width, max_height=max_height, anti_moire=anti_moire)
            p, _ = apply_eink_enhancement(
                p,
                grayscale=grayscale,
                preserve_color_pages=preserve_color_pages,
                contrast=contrast,
                gamma=gamma,
                auto_levels=auto_levels,
                eink_4bit=eink_4bit,
                dither=dither,
            )
            processed.append((p, meta))
        return processed


def process_page_image(
    source_path: Path,
    *,
    auto_crop: bool,
    crop_threshold: int,
    spread_mode: SpreadMode,
    grayscale: bool,
    contrast: float,
    gamma: float,
    max_width: int | None,
    max_height: int | None,
    crop_black_borders: bool = False,
    preserve_color_pages: bool = False,
    eink_4bit: bool = False,
    dither: bool = False,
    auto_levels: bool = False,
    anti_moire: bool = False,
    remove_blank_pages: bool = False,
    slice_webtoon: bool = False,
    panel_split: bool = False,
    reading_direction: ReadingDirection = ReadingDirection.RTL,
) -> list[Image.Image]:
    """Full per-page image processing pipeline returning 0+ processed PIL images."""
    return [
        img
        for img, _ in process_page_image_with_meta(
            source_path,
            auto_crop=auto_crop,
            crop_threshold=crop_threshold,
            spread_mode=spread_mode,
            grayscale=grayscale,
            contrast=contrast,
            gamma=gamma,
            max_width=max_width,
            max_height=max_height,
            crop_black_borders=crop_black_borders,
            preserve_color_pages=preserve_color_pages,
            eink_4bit=eink_4bit,
            dither=dither,
            auto_levels=auto_levels,
            anti_moire=anti_moire,
            remove_blank_pages=remove_blank_pages,
            slice_webtoon=slice_webtoon,
            panel_split=panel_split,
            reading_direction=reading_direction,
        )
    ]


def preview_single_page(
    source_path: Path,
    *,
    auto_crop: bool,
    crop_black_borders: bool,
    crop_threshold: int,
    spread_mode: SpreadMode,
    slice_webtoon: bool,
    panel_split: bool,
    grayscale: bool,
    preserve_color_pages: bool,
    eink_4bit: bool,
    dither: bool,
    auto_levels: bool,
    anti_moire: bool,
    contrast: float,
    gamma: float,
    max_width: int | None,
    max_height: int | None,
    image_encoding: ImageEncoding,
    quality: int,
) -> dict[str, Any]:
    """Generate a live Before vs After preview (base64 data URIs + exact byte/dimension/color metrics)."""
    orig_bytes = source_path.read_bytes()
    with Image.open(source_path) as raw:
        orig_img = normalize_image_mode(raw)
        orig_w, orig_h = orig_img.size
        detected_color = is_color_page(orig_img)
        detected_blank = is_blank_page(orig_img)
        thumb = orig_img.copy()
        thumb.thumbnail((1100, 1600), Image.Resampling.LANCZOS)
        orig_preview_buf = io.BytesIO()
        thumb.save(orig_preview_buf, format="JPEG", quality=85)
        orig_data_uri = "data:image/jpeg;base64," + base64.b64encode(orig_preview_buf.getvalue()).decode("ascii")

    processed_list = process_page_image(
        source_path,
        auto_crop=auto_crop,
        crop_black_borders=crop_black_borders,
        crop_threshold=crop_threshold,
        spread_mode=spread_mode,
        slice_webtoon=slice_webtoon,
        panel_split=panel_split,
        grayscale=grayscale,
        preserve_color_pages=preserve_color_pages,
        eink_4bit=eink_4bit,
        dither=dither,
        auto_levels=auto_levels,
        anti_moire=anti_moire,
        contrast=contrast,
        gamma=gamma,
        max_width=max_width,
        max_height=max_height,
    )

    after_variants: list[dict[str, Any]] = []
    total_after_bytes = 0
    for idx, pil_img in enumerate(processed_list):
        encoded, ext, mime = encode_image(pil_img, image_encoding, quality=quality)
        total_after_bytes += len(encoded)
        after_variants.append(
            {
                "index": idx,
                "width": pil_img.width,
                "height": pil_img.height,
                "bytes": len(encoded),
                "ext": ext,
                "mode": pil_img.mode,
                "data_uri": f"data:{mime};base64," + base64.b64encode(encoded).decode("ascii"),
            }
        )

    orig_size = len(orig_bytes)
    savings_pct = round((1.0 - (total_after_bytes / max(1, orig_size))) * 100.0, 1)

    return {
        "before": {
            "width": orig_w,
            "height": orig_h,
            "bytes": orig_size,
            "detected_color": detected_color,
            "detected_blank": detected_blank,
            "data_uri": orig_data_uri,
        },
        "after_pages": after_variants,
        "after_total_bytes": total_after_bytes,
        "pages_generated": len(after_variants),
        "savings_percent": savings_pct,
    }


def make_cover_thumbnail(source_path: Path, dest_path: Path, max_size: tuple[int, int] = (600, 900)) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source_path) as raw:
        img = normalize_image_mode(raw)
        img.thumbnail(max_size, Image.Resampling.LANCZOS)
        img.save(dest_path, format="JPEG", quality=86, optimize=True)
    return dest_path


def is_solid_image(img: Image.Image) -> bool:
    extrema = ImageChops.difference(img.convert("L"), Image.new("L", img.size, 255)).getextrema()
    return extrema == (0, 0)


def iter_chapter_images(chapter_folders: Iterable[Path]) -> list[tuple[int, Path]]:
    result: list[tuple[int, Path]] = []
    for idx, folder in enumerate(chapter_folders):
        for img_path in list_sorted_images(folder):
            result.append((idx, img_path))
    return result
