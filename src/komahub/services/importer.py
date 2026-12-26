from __future__ import annotations

import posixpath
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree as ET

from komahub.config import Settings
from komahub.db import Database
from komahub.services.bubbles_core import save_bubble_map_atomic, validate_bubble_map
from komahub.services.cbz_loader import (
    MUPDF_CBZ_EXTENSIONS,
    is_macosx_entry,
    mupdf_natcasecmp_key,
    read_embedded_bubbles_json,
)
from komahub.services.imaging import (
    is_image_file,
    list_sorted_images,
    make_cover_thumbnail,
    natural_sort_key,
)

# Explicit chapter markers take absolute priority over numbers embedded inside titles (e.g. "Mob Psycho 100 - Cap 03")
_EXPLICIT_CHAPTER_RE = re.compile(
    r"(?:\bcap(?:[ií]tulo|\.)?|\bch(?:apter|\.)?|\bc\b|\bep(?:isode|\.)?|#)\s*[-:_]?\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)
_EXPLICIT_VOL_RE = re.compile(
    r"(?:\bvol(?:ume|\.)?|\btomo|\bv)\s*[-:_]?\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)
# Trailing standalone chapter number after separator: "Mob Psycho 100 - 03" or "20th Century Boys - 12"
_TRAILING_SEP_NUM_RE = re.compile(r"[-–—_]\s*(\d+(?:[.,]\d+)?)\s*$")
_STANDALONE_NUM_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*$")
# Protected title patterns like "20th", "3rd", "Lv999" that should never be mistaken for chapter numbers
_ORDINAL_OR_LEVEL_RE = re.compile(r"\b(?:lv\.?\s*\d+|\d+(?:st|nd|rd|th))\b", re.IGNORECASE)
_ANY_NUM_RE = re.compile(r"(?<![A-Za-z])(\d+(?:[.,]\d+)?)(?![A-Za-z])")

ARCHIVE_EXTENSIONS = {".cbz", ".zip", ".epub", ".pdf", ".cb7", ".cbr"}


def infer_series_title_from_stem(stem: str) -> str:
    """Extract clean series title while preserving numbers that belong to the title (e.g., Mob Psycho 100, 20th Century Boys, 86)."""
    cleaned = re.split(
        r"\s*[-–—]\s*(?:vol(?:ume|\.)?|cap(?:[ií]tulo|\.)?|ch(?:apter|\.)?|#\d|\d+(?:[.,]\d+)?\s*$)",
        stem,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()
    if cleaned:
        # Also remove trailing "Vol. 01" or "Cap 01" without dash separator
        cleaned = re.sub(
            r"\s+(?:vol(?:ume|\.)?|cap(?:[ií]tulo|\.)?|ch(?:apter|\.)?)\s*\d+(?:[.,]\d+)?\s*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
    return cleaned or stem


def infer_chapter_number(name: str, fallback: str = "1", series_title: str | None = None) -> str:
    """
    Smart chapter number parser that avoids confusing numbers in titles
    (e.g. 'Mob Psycho 100 - Cap 03', '20th Century Boys - 12', '86 - Ch 1') with chapter numbers.
    """
    working = name.strip()
    if series_title:
        # Strip known series title prefix first so numbers inside the title are ignored
        prefix_re = re.compile(r"^" + re.escape(series_title.strip()), re.IGNORECASE)
        stripped = prefix_re.sub("", working).strip(" -–—_")
        if stripped:
            working = stripped

    # 1. Explicit chapter keyword ("Cap 03", "Ch. 12", "#4")
    match = _EXPLICIT_CHAPTER_RE.search(working)
    if match:
        return match.group(1).replace(",", ".")

    # 2. Pure numeric folder/filename ("01", "12.5")
    pure = _STANDALONE_NUM_RE.match(working)
    if pure:
        return pure.group(1).replace(",", ".")

    # 3. Trailing number after a dash/separator ("Mob Psycho 100 - 03")
    sep = _TRAILING_SEP_NUM_RE.search(working)
    if sep:
        return sep.group(1).replace(",", ".")

    # 4. Explicit volume keyword when file represents a full volume ("Vol. 02")
    vol_m = _EXPLICIT_VOL_RE.search(working)
    if vol_m:
        return vol_m.group(1).replace(",", ".")

    # 5. Last standalone number after removing ordinals/levels like "20th", "Lv999"
    sanitized = _ORDINAL_OR_LEVEL_RE.sub("", working)
    nums = _ANY_NUM_RE.findall(sanitized)
    if nums:
        # If the whole string looks like a pure title ending with a number ("Mob Psycho 100"), don't guess 100
        if series_title and working.lower() == name.strip().lower():
            return fallback
        return nums[-1].replace(",", ".")
    return fallback


def infer_volume_number(name: str) -> str | None:
    m = _EXPLICIT_VOL_RE.search(name)
    return m.group(1).replace(",", ".") if m else None


def parse_comic_info_bytes(data: bytes) -> dict[str, Any]:
    """Extract metadata from ComicInfo.xml if present inside an imported CBZ."""
    meta: dict[str, Any] = {}
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return meta

    def get_text(tag: str) -> str:
        el = root.find(tag)
        return el.text.strip() if el is not None and el.text else ""

    meta["series"] = get_text("Series")
    meta["title"] = get_text("Title")
    meta["number"] = get_text("Number")
    meta["volume"] = get_text("Volume")
    meta["summary"] = get_text("Summary")
    meta["author"] = get_text("Writer")
    meta["artist"] = get_text("Penciller")
    meta["language"] = get_text("LanguageISO")
    genre = get_text("Genre")
    if genre:
        meta["tags"] = [g.strip() for g in genre.split(",") if g.strip()]
    manga_flag = get_text("Manga").lower()
    if "righttoleft" in manga_flag or manga_flag == "yes":
        meta["reading_direction"] = "rtl"
    return meta


def _ensure_series(
    db: Database,
    *,
    series_id: int | None,
    series_title: str,
    author: str = "",
    artist: str = "",
    description: str = "",
    language: str = "pt-BR",
    reading_direction: str = "rtl",
    tags: list[str] | None = None,
    source_info: str = "local",
) -> dict[str, Any]:
    if series_id is not None:
        existing = db.get_series(series_id)
        if not existing:
            raise ValueError(f"Série {series_id} não encontrada.")
        return existing
    by_title = db.find_series_by_title(series_title)
    if by_title:
        return by_title
    return db.create_series(
        title=series_title,
        author=author,
        artist=artist,
        description=description,
        language=language,
        reading_direction=reading_direction,
        tags=tags or [],
        source_info=source_info,
    )


def _ensure_cover_from_chapter(
    settings: Settings,
    db: Database,
    series: dict[str, Any],
    chapter_folder: Path,
) -> None:
    if series.get("has_cover"):
        return
    images = list_sorted_images(chapter_folder)
    if not images:
        return
    cover_dest = settings.covers_dir / f"series_{series['id']}.jpg"
    try:
        make_cover_thumbnail(images[0], cover_dest)
        db.update_series(int(series["id"]), cover_path=str(cover_dest))
    except Exception:
        pass


def _allocate_chapter_dir(settings: Settings, series_id: int, chapter_hint: str) -> Path:
    base = settings.library_dir / f"series_{series_id}"
    base.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", chapter_hint).strip("_") or "ch"
    candidate = base / safe
    idx = 1
    while candidate.exists():
        candidate = base / f"{safe}_{idx}"
        idx += 1
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def _copy_images_to_chapter_dir(image_paths: list[Path], dest_dir: Path) -> tuple[int, int]:
    total_size = 0
    count = 0
    for idx, src in enumerate(sorted(image_paths, key=natural_sort_key), start=1):
        ext = src.suffix.lower() or ".png"
        dst = dest_dir / f"{idx:04d}{ext}"
        shutil.copy2(src, dst)
        total_size += dst.stat().st_size
        count += 1
    return count, total_size


def import_image_bytes_as_chapter(
    settings: Settings,
    db: Database,
    *,
    images: list[tuple[str, bytes]],
    series_id: int | None = None,
    series_title: str = "Nova Série",
    chapter_number: str = "1",
    chapter_title: str = "",
    volume: str | None = None,
    source_name: str = "upload",
    author: str = "",
    description: str = "",
    language: str = "pt-BR",
    reading_direction: str = "rtl",
    tags: list[str] | None = None,
    preserve_order: bool = False,
    allow_mupdf_extensions: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    def _is_accepted_image(name: str) -> bool:
        if allow_mupdf_extensions:
            return posixpath.splitext(name.replace("\\", "/"))[1].lower() in MUPDF_CBZ_EXTENSIONS
        return is_image_file(name)

    valid = [(name, data) for name, data in images if _is_accepted_image(name) and data]
    if not valid:
        raise ValueError("Nenhuma imagem válida encontrada para importar.")
    if not preserve_order:
        valid.sort(key=lambda pair: natural_sort_key(pair[0]))

    series = _ensure_series(
        db,
        series_id=series_id,
        series_title=series_title,
        author=author,
        description=description,
        language=language,
        reading_direction=reading_direction,
        tags=tags,
        source_info=source_name,
    )

    dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{chapter_number}")
    total_size = 0
    for idx, (orig_name, payload) in enumerate(valid, start=1):
        ext = Path(orig_name).suffix.lower() or ".png"
        out_file = dest_dir / f"{idx:04d}{ext}"
        out_file.write_bytes(payload)
        total_size += len(payload)

    chapter = db.create_chapter(
        series_id=int(series["id"]),
        number=chapter_number,
        folder_path=str(dest_dir),
        page_count=len(valid),
        size_bytes=total_size,
        title=chapter_title,
        volume=volume,
        source_name=source_name,
    )
    _ensure_cover_from_chapter(settings, db, series, dest_dir)
    return db.get_series(int(series["id"])) or series, chapter


def import_pdf_file(
    settings: Settings,
    db: Database,
    pdf_path: Path,
    *,
    series_id: int | None = None,
    series_title: str | None = None,
    chapter_number: str | None = None,
    chapter_title: str = "",
    volume: str | None = None,
    source_name: str = "local",
    language: str = "pt-BR",
    reading_direction: str = "rtl",
    dpi: int = 180,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract all pages from a PDF into clean PNG pages via PyMuPDF."""
    try:
        import pymupdf
    except ImportError as exc:
        raise ValueError("PyMuPDF (pymupdf) não está instalado para importar PDFs.") from exc

    doc = pymupdf.open(str(pdf_path))
    try:
        meta = doc.metadata or {}
        if len(doc) == 0:
            raise ValueError(f"O PDF {pdf_path.name} não possui páginas.")

        extracted: list[tuple[str, bytes]] = []
        zoom = dpi / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)

        for idx, page in enumerate(doc, start=1):
            imgs = page.get_images(full=True)
            if len(imgs) == 1:
                xref = imgs[0][0]
                base = doc.extract_image(xref)
                if base and base.get("width", 0) >= 500 and base.get("height", 0) >= 500:
                    ext = str(base.get("ext") or "png").lower()
                    if f".{ext}" in {".png", ".jpg", ".jpeg", ".webp"}:
                        extracted.append((f"{idx:04d}.{ext}", base["image"]))
                        continue

            pix = page.get_pixmap(matrix=matrix, alpha=False)
            extracted.append((f"{idx:04d}.png", pix.tobytes("png")))
    finally:
        doc.close()

    stem = pdf_path.stem
    raw_meta_title = str(meta.get("title") or "").strip()
    resolved_series = series_title or infer_series_title_from_stem(raw_meta_title or stem)
    resolved_num = chapter_number or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
    resolved_vol = volume or infer_volume_number(stem)
    resolved_author = str(meta.get("author") or "")

    return import_image_bytes_as_chapter(
        settings,
        db,
        images=extracted,
        series_id=series_id,
        series_title=resolved_series,
        chapter_number=resolved_num,
        chapter_title=chapter_title or stem,
        volume=resolved_vol,
        source_name=source_name,
        author=resolved_author,
        language=language,
        reading_direction=reading_direction,
    )


def import_cb7_file(
    settings: Settings,
    db: Database,
    cb7_path: Path,
    *,
    series_id: int | None = None,
    series_title: str | None = None,
    chapter_number: str | None = None,
    chapter_title: str = "",
    volume: str | None = None,
    source_name: str = "local",
    language: str = "pt-BR",
    reading_direction: str = "rtl",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract images & optional ComicInfo.xml from a .cb7 (7-Zip) comic archive."""
    try:
        import py7zr
    except ImportError as exc:
        raise ValueError("Pacote py7zr não está instalado para importar arquivos .cb7.") from exc

    meta: dict[str, Any] = {}
    extracted: list[tuple[str, bytes]] = []

    with tempfile.TemporaryDirectory(dir=str(settings.tmp_dir)) as tmp_str:
        tmp_dir = Path(tmp_str)
        with py7zr.SevenZipFile(cb7_path, mode="r") as archive:
            archive.extractall(path=tmp_dir)
        for p in sorted(tmp_dir.rglob("*"), key=natural_sort_key):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.name.lower() == "comicinfo.xml":
                meta = parse_comic_info_bytes(p.read_bytes())
            elif is_image_file(p):
                extracted.append((p.relative_to(tmp_dir).as_posix(), p.read_bytes()))

    if not extracted:
        raise ValueError(f"Nenhuma imagem encontrada dentro de {cb7_path.name}.")

    stem = cb7_path.stem
    resolved_series = series_title or meta.get("series") or infer_series_title_from_stem(stem)
    resolved_num = chapter_number or meta.get("number") or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
    resolved_vol = volume or meta.get("volume") or infer_volume_number(stem)

    return import_image_bytes_as_chapter(
        settings,
        db,
        images=extracted,
        series_id=series_id,
        series_title=resolved_series,
        chapter_number=resolved_num,
        chapter_title=chapter_title or meta.get("title") or "",
        volume=resolved_vol,
        source_name=source_name,
        author=meta.get("author", ""),
        description=meta.get("summary", ""),
        language=meta.get("language") or language,
        reading_direction=meta.get("reading_direction") or reading_direction,
        tags=meta.get("tags"),
    )


def import_cbr_file(
    settings: Settings,
    db: Database,
    cbr_path: Path,
    *,
    series_id: int | None = None,
    series_title: str | None = None,
    chapter_number: str | None = None,
    chapter_title: str = "",
    volume: str | None = None,
    source_name: str = "local",
    language: str = "pt-BR",
    reading_direction: str = "rtl",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Import a .cbr archive (handles misnamed ZIPs natively, or real RARs via 7z/unrar/bsdtar if installed)."""
    extractor = shutil.which("7z") or shutil.which("unrar") or shutil.which("bsdtar")
    if not extractor:
        raise ValueError(
            f"O arquivo {cbr_path.name} está em formato RAR (.cbr). Instale '7-Zip' (7z) ou 'unrar' no PATH para extrair arquivos RAR."
        )

    meta: dict[str, Any] = {}
    extracted: list[tuple[str, bytes]] = []
    with tempfile.TemporaryDirectory(dir=str(settings.tmp_dir)) as tmp_str:
        tmp_dir = Path(tmp_str)
        exe_name = Path(extractor).name.lower()
        if "7z" in exe_name:
            cmd = [extractor, "x", "-y", f"-o{tmp_dir}", str(cbr_path)]
        elif "unrar" in exe_name:
            cmd = [extractor, "x", "-y", str(cbr_path), str(tmp_dir) + "\\"]
        else:
            cmd = [extractor, "-xf", str(cbr_path), "-C", str(tmp_dir)]
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
        if proc.returncode != 0:
            raise ValueError(f"Falha ao extrair {cbr_path.name}: {proc.stderr.decode('utf-8', errors='replace')[:200]}")

        for p in sorted(tmp_dir.rglob("*"), key=natural_sort_key):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.name.lower() == "comicinfo.xml":
                meta = parse_comic_info_bytes(p.read_bytes())
            elif is_image_file(p):
                extracted.append((p.relative_to(tmp_dir).as_posix(), p.read_bytes()))

    if not extracted:
        raise ValueError(f"Nenhuma imagem encontrada dentro de {cbr_path.name}.")

    stem = cbr_path.stem
    resolved_series = series_title or meta.get("series") or infer_series_title_from_stem(stem)
    resolved_num = chapter_number or meta.get("number") or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
    resolved_vol = volume or meta.get("volume") or infer_volume_number(stem)

    return import_image_bytes_as_chapter(
        settings,
        db,
        images=extracted,
        series_id=series_id,
        series_title=resolved_series,
        chapter_number=resolved_num,
        chapter_title=chapter_title or meta.get("title") or "",
        volume=resolved_vol,
        source_name=source_name,
        author=meta.get("author", ""),
        description=meta.get("summary", ""),
        language=meta.get("language") or language,
        reading_direction=meta.get("reading_direction") or reading_direction,
        tags=meta.get("tags"),
    )


def import_archive_file(
    settings: Settings,
    db: Database,
    archive_path: Path,
    *,
    series_id: int | None = None,
    series_title: str | None = None,
    chapter_number: str | None = None,
    chapter_title: str = "",
    volume: str | None = None,
    source_name: str = "local",
    language: str = "pt-BR",
    reading_direction: str = "rtl",
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Import a .cbz, .zip, .epub, .pdf, .cb7, or .cbr file by extracting its pages in reading order."""
    suffix = archive_path.suffix.lower()
    if suffix == ".pdf":
        return import_pdf_file(
            settings,
            db,
            archive_path,
            series_id=series_id,
            series_title=series_title,
            chapter_number=chapter_number,
            chapter_title=chapter_title,
            volume=volume,
            source_name=source_name,
            language=language,
            reading_direction=reading_direction,
        )
    if suffix == ".cb7":
        return import_cb7_file(
            settings,
            db,
            archive_path,
            series_id=series_id,
            series_title=series_title,
            chapter_number=chapter_number,
            chapter_title=chapter_title,
            volume=volume,
            source_name=source_name,
            language=language,
            reading_direction=reading_direction,
        )
    if suffix == ".cbr" and not zipfile.is_zipfile(archive_path):
        return import_cbr_file(
            settings,
            db,
            archive_path,
            series_id=series_id,
            series_title=series_title,
            chapter_number=chapter_number,
            chapter_title=chapter_title,
            volume=volume,
            source_name=source_name,
            language=language,
            reading_direction=reading_direction,
        )

    if not zipfile.is_zipfile(archive_path):
        raise ValueError(f"Arquivo não é um CBZ/ZIP/EPUB/PDF/CB7/CBR válido: {archive_path.name}")

    meta: dict[str, Any] = {}
    extracted: list[tuple[str, bytes]] = []
    raw_bubbles = read_embedded_bubbles_json(archive_path)
    has_embedded_bubbles = raw_bubbles is not None

    with zipfile.ZipFile(archive_path, "r") as zf:
        infos = zf.infolist()
        total_entries = max(1, len(infos))
        for idx, info in enumerate(infos, start=1):
            if info.is_dir() or (info.flag_bits & 0x1):
                continue
            name = info.filename
            if is_macosx_entry(name) or Path(name).name.startswith("."):
                continue
            ext = posixpath.splitext(name.replace("\\", "/"))[1].lower()
            if Path(name).name.lower() == "comicinfo.xml":
                meta = parse_comic_info_bytes(zf.read(info))
            elif (ext in MUPDF_CBZ_EXTENSIONS) if has_embedded_bubbles else is_image_file(name):
                extracted.append((name, zf.read(info)))
            if progress_cb and (idx == 1 or idx % 8 == 0 or idx == total_entries):
                progress_cb(idx, total_entries + 2, f"Extraindo {archive_path.name} ({idx}/{total_entries})...")

    if not extracted:
        raise ValueError(f"Nenhuma imagem encontrada dentro de {archive_path.name}.")

    if progress_cb:
        progress_cb(total_entries + 1, total_entries + 2, f"Salvando {archive_path.name} ({len(extracted)} páginas)...")

    embedded_bubbles = (
        validate_bubble_map(raw_bubbles, expected_pages=len(extracted))
        if raw_bubbles is not None
        else None
    )
    if embedded_bubbles is not None:
        extracted.sort(key=lambda pair: mupdf_natcasecmp_key(pair[0]))

    stem = archive_path.stem
    resolved_series = series_title or meta.get("series") or infer_series_title_from_stem(stem)
    resolved_num = (
        chapter_number
        or meta.get("number")
        or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
    )
    resolved_vol = volume or meta.get("volume") or infer_volume_number(stem)
    resolved_title = chapter_title or meta.get("title") or ""
    resolved_lang = meta.get("language") or language
    resolved_dir = meta.get("reading_direction") or reading_direction

    series, chapter = import_image_bytes_as_chapter(
        settings,
        db,
        images=extracted,
        series_id=series_id,
        series_title=resolved_series,
        chapter_number=resolved_num,
        chapter_title=resolved_title,
        volume=resolved_vol,
        source_name=source_name,
        author=meta.get("author", ""),
        description=meta.get("summary", ""),
        language=resolved_lang,
        reading_direction=resolved_dir,
        tags=meta.get("tags"),
        preserve_order=embedded_bubbles is not None,
        allow_mupdf_extensions=has_embedded_bubbles,
    )
    if embedded_bubbles is not None and chapter["page_count"] == len(extracted):
        save_bubble_map_atomic(Path(chapter["folder_path"]) / "bubbles.json", embedded_bubbles)
    return series, chapter


def import_local_path(
    settings: Settings,
    db: Database,
    raw_path: str,
    *,
    series_id: int | None = None,
    series_title: str | None = None,
    chapter_number: str | None = None,
    volume: str | None = None,
    language: str = "pt-BR",
    reading_direction: str = "rtl",
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Import a local CBZ/ZIP/EPUB/PDF file, a single folder of PNGs, or a series folder containing chapter subfolders/archives."""
    target = Path(raw_path).expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Caminho não encontrado: {target}")

    imported_chapters: list[dict[str, Any]] = []
    final_series: dict[str, Any] | None = None

    if target.is_file():
        if progress_cb:
            progress_cb(0, 100, f"Abrindo {target.name}...")
        series, chapter = import_archive_file(
            settings,
            db,
            target,
            series_id=series_id,
            series_title=series_title,
            chapter_number=chapter_number,
            volume=volume,
            source_name="local",
            language=language,
            reading_direction=reading_direction,
            progress_cb=progress_cb,
        )
        if progress_cb:
            progress_cb(100, 100, f"Importado: {target.name}")
        return {"series": series, "chapters": [chapter]}

    direct_images = list_sorted_images(target)
    if direct_images:
        if progress_cb:
            progress_cb(1, 3, f"Copiando {len(direct_images)} páginas de {target.name}...")
        has_ch_hint = bool(_EXPLICIT_CHAPTER_RE.search(target.name) or _EXPLICIT_VOL_RE.search(target.name))
        resolved_title = series_title or (target.parent.name if series_id is None and has_ch_hint else target.name)
        resolved_num = chapter_number or infer_chapter_number(target.name, fallback="1", series_title=resolved_title)
        resolved_vol = volume or infer_volume_number(target.name)
        series = _ensure_series(
            db,
            series_id=series_id,
            series_title=resolved_title,
            language=language,
            reading_direction=reading_direction,
            source_info="local",
        )
        dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{resolved_num}")
        page_count, size_bytes = _copy_images_to_chapter_dir(direct_images, dest_dir)
        if progress_cb:
            progress_cb(2, 3, f"Registrando capítulo {resolved_num}...")
        chapter = db.create_chapter(
            series_id=int(series["id"]),
            number=resolved_num,
            folder_path=str(dest_dir),
            page_count=page_count,
            size_bytes=size_bytes,
            title=target.name,
            volume=resolved_vol,
            source_name="local",
        )
        _ensure_cover_from_chapter(settings, db, series, dest_dir)
        if progress_cb:
            progress_cb(3, 3, f"Importado: {target.name}")
        return {"series": db.get_series(int(series["id"])) or series, "chapters": [chapter]}

    resolved_series_title = series_title or target.name
    series = _ensure_series(
        db,
        series_id=series_id,
        series_title=resolved_series_title,
        language=language,
        reading_direction=reading_direction,
        source_info="local",
    )
    final_series = series

    children = sorted(target.iterdir(), key=natural_sort_key)
    candidates: list[tuple[str, Path, list[Path] | None]] = []
    for child in children:
        if child.is_dir():
            sub_images = list_sorted_images(child)
            if sub_images:
                candidates.append(("dir", child, sub_images))
        elif child.is_file() and child.suffix.lower() in ARCHIVE_EXTENSIONS:
            candidates.append(("archive", child, None))

    total_items = len(candidates)
    seq = 1
    for item_idx, (kind, child, sub_images) in enumerate(candidates, start=1):
        if progress_cb:
            progress_cb(
                item_idx - 1,
                max(1, total_items),
                f"Importando {child.name} ({item_idx}/{total_items})...",
            )
        if kind == "dir" and sub_images:
            num = infer_chapter_number(child.name, fallback=str(seq), series_title=series["title"])
            vol = volume or infer_volume_number(child.name)
            dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{num}")
            page_count, size_bytes = _copy_images_to_chapter_dir(sub_images, dest_dir)
            ch = db.create_chapter(
                series_id=int(series["id"]),
                number=num,
                folder_path=str(dest_dir),
                page_count=page_count,
                size_bytes=size_bytes,
                title=child.name,
                volume=vol,
                source_name="local",
            )
            _ensure_cover_from_chapter(settings, db, series, dest_dir)
            series = db.get_series(int(series["id"])) or series
            imported_chapters.append(ch)
            seq += 1
        elif kind == "archive":
            series, ch = import_archive_file(
                settings,
                db,
                child,
                series_id=int(series["id"]),
                series_title=series["title"],
                chapter_number=infer_chapter_number(child.stem, fallback=str(seq), series_title=series["title"]),
                volume=volume or infer_volume_number(child.stem),
                source_name="local",
                language=language,
                reading_direction=reading_direction,
            )
            imported_chapters.append(ch)
            seq += 1
        if progress_cb:
            progress_cb(
                item_idx,
                max(1, total_items),
                f"Importado {child.name} ({item_idx}/{total_items})",
            )

    if not imported_chapters:
        raise ValueError(f"Nenhuma imagem ou arquivo CBZ/ZIP/EPUB/PDF encontrado em {target}.")

    return {"series": db.get_series(int(final_series["id"])) or final_series, "chapters": imported_chapters}
