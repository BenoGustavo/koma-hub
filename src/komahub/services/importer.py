from __future__ import annotations

import hashlib
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from dataclasses import dataclass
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


class ImportCancelledError(Exception):
    """Raised when an active local import is cancelled by the user."""


# Explicit chapter markers take absolute priority over numbers embedded inside titles (e.g. "Mob Psycho 100 - Cap 03")
_EXPLICIT_CHAPTER_RE = re.compile(
    r"(?:\bcap(?:[ií]tulo|\.)?|\bch(?:apter|\.)?|\bc\b|\bep(?:isode|\.)?|#)\s*[-:_]?\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)
_EXPLICIT_VOL_RE = re.compile(
    r"(?:\bvol(?:ume|\.)?|\btomo|\bv\.?)\s*[-:_]?\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)
# Trailing standalone chapter number after separator: "Mob Psycho 100 - 03" or "20th Century Boys - 12"
_TRAILING_SEP_NUM_RE = re.compile(r"[-–—_]\s*(\d+(?:[.,]\d+)?)\s*$")
_STANDALONE_NUM_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*$")
# Protected title patterns like "20th", "3rd", "Lv999" that should never be mistaken for chapter numbers
_ORDINAL_OR_LEVEL_RE = re.compile(r"\b(?:lv\.?\s*\d+|\d+(?:st|nd|rd|th))\b", re.IGNORECASE)
_ANY_NUM_RE = re.compile(r"(?<![A-Za-z])(\d+(?:[.,]\d+)?)(?![A-Za-z])")

# Pure volume/chapter/number labels without any series name prefix (e.g. "Vol 01", "Cap 03", "v01", "01")
_PURE_CH_OR_VOL_RE = re.compile(
    r"^(?:(?:vol(?:ume|\.)?|tomo|v\.?|cap(?:[ií]tulo|\.)?|ch(?:apter|\.)?|c|ep(?:isode|\.)?|#)\s*[-:_]?\s*)?"
    r"\d+(?:[.,]\d+)?(?:\s*[-–—]\s*\d+(?:[.,]\d+)?)?$",
    re.IGNORECASE,
)
_PURE_KEYWORD_MARKER_RE = re.compile(
    r"^(?:vol(?:ume|\.)?|tomo|v\.?|cap(?:[ií]tulo|\.)?|ch(?:apter|\.)?|ep(?:isode|\.)?|#)\s*[-:_]?\s*\d+(?:[.,]\d+)?$",
    re.IGNORECASE,
)
_TRAILING_BRACKET_TAG_RE = re.compile(r"\s*[\[\(][^\]\)]*[\]\)]\s*$")
_DASH_SUFFIX_SPLIT_RE = re.compile(
    r"\s*[-–—]\s*(?:vol(?:ume|\.)?|tomo|v\.?\s*\d|cap(?:[ií]tulo|\.)?|ch(?:apter|\.)?|ep(?:isode|\.)?|#\d|\d+(?:[.,]\d+)?\s*$)",
    re.IGNORECASE,
)
_TRAILING_MARKER_RE = re.compile(
    r"\s+(?:vol(?:ume|\.)?|tomo|v\.?|cap(?:[ií]tulo|\.)?|ch(?:apter|\.)?|ep(?:isode|\.)?|#)\s*[-:_]?\s*"
    r"\d+(?:[.,]\d+)?(?:\s*[-–—]\s*\d+(?:[.,]\d+)?)?\s*$",
    re.IGNORECASE,
)

# Generic folder container names that should not override individual series titles
_GENERIC_CONTAINER_NAMES = {
    "manga",
    "mangas",
    "mangá",
    "mangás",
    "books",
    "book",
    "livros",
    "comics",
    "comic",
    "hqs",
    "hq",
    "downloads",
    "download",
    "kindle",
    "koreader",
    "kobo",
    "ebooks",
    "ebook",
    "biblioteca",
    "library",
    "documents",
    "documentos",
    "leitura",
    "reading",
    "acervo",
    "quadrinhos",
}

_LOWERCASE_TITLE_WORDS = {"de", "da", "do", "das", "dos", "e", "em", "of", "the", "a", "an", "in", "on", "no", "na", "to"}

ARCHIVE_EXTENSIONS = {".cbz", ".zip", ".epub", ".pdf", ".cb7", ".cbr"}
TANKOBON_MIN_PAGES = 80


def _normalize_underscores(text: str) -> str:
    stripped = text.strip()
    if "_" in stripped and " " not in stripped:
        return re.sub(r"_+", " ", stripped).strip()
    return stripped


def _strip_trailing_brackets(text: str) -> str:
    working = text.strip()
    for _ in range(4):
        nxt = _TRAILING_BRACKET_TAG_RE.sub("", working).strip()
        if not nxt or nxt == working:
            break
        working = nxt
    return working


def _smart_title_case(text: str) -> str:
    """Title-case all-lowercase stems (e.g. 'dragon ball' -> 'Dragon Ball') without altering intentional mixed casing."""
    s = text.strip()
    if not s or not any(c.isalpha() for c in s):
        return s
    if s != s.lower():
        return s
    words = s.split()
    out: list[str] = []
    for idx, w in enumerate(words):
        if idx > 0 and w in _LOWERCASE_TITLE_WORDS:
            out.append(w)
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def normalize_volume_label(raw: str | None) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", ".")
    if not s:
        return None
    if s.isdigit():
        return f"{int(s):02d}"
    return s


def infer_series_title_from_stem(stem: str) -> str:
    """Extract clean series title while preserving numbers that belong to the title (e.g., Mob Psycho 100, 20th Century Boys, 86)."""
    working = _strip_trailing_brackets(_normalize_underscores(stem))
    cleaned = _DASH_SUFFIX_SPLIT_RE.split(working, maxsplit=1)[0].strip()
    if cleaned:
        # Remove trailing volume/chapter markers without dash separator (loop handles "Vol. 01 Cap. 05")
        for _ in range(2):
            nxt = _TRAILING_MARKER_RE.sub("", cleaned).strip(" -–—")
            if not nxt or nxt == cleaned:
                break
            cleaned = nxt
        cleaned = _strip_trailing_brackets(cleaned).strip(" -–—")
    return cleaned or working or stem


def extract_explicit_series_from_stem(stem: str) -> str | None:
    """
    Extract an explicit series title from a filename stem, or return None if the stem is only
    a chapter/volume/number label (like 'Vol 01', 'Cap 03', 'v01', '01') so the parent folder name is used.
    """
    working = _strip_trailing_brackets(_normalize_underscores(stem))
    if not working or _PURE_CH_OR_VOL_RE.match(working):
        return None
    cleaned = infer_series_title_from_stem(stem)
    if not cleaned or _PURE_KEYWORD_MARKER_RE.match(cleaned):
        return None
    return _smart_title_case(cleaned)


def infer_chapter_number(name: str, fallback: str = "1", series_title: str | None = None) -> str:
    """
    Smart chapter number parser that avoids confusing numbers in titles
    (e.g. 'Mob Psycho 100 - Cap 03', '20th Century Boys - 12', '86 - Ch 1') with chapter numbers.
    """
    working = _strip_trailing_brackets(_normalize_underscores(name))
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

    # 4. Explicit volume keyword when file represents a full volume ("Vol. 02", "v01")
    vol_m = _EXPLICIT_VOL_RE.search(working)
    if vol_m:
        return vol_m.group(1).replace(",", ".")

    # 5. Last standalone number after removing ordinals/levels like "20th", "Lv999"
    sanitized = _ORDINAL_OR_LEVEL_RE.sub("", working)
    nums = _ANY_NUM_RE.findall(sanitized)
    if nums:
        # If the whole string looks like a pure title ending with a number ("Mob Psycho 100"), don't guess 100
        if series_title and working.lower() == _strip_trailing_brackets(_normalize_underscores(name)).lower():
            return fallback
        return nums[-1].replace(",", ".")
    return fallback


def infer_volume_number(name: str) -> str | None:
    working = _strip_trailing_brackets(_normalize_underscores(name))
    m = _EXPLICIT_VOL_RE.search(working)
    return normalize_volume_label(m.group(1)) if m else None


def parse_comic_info_bytes(data: bytes) -> dict[str, Any]:
    """Extract metadata from ComicInfo.xml if present inside an imported CBZ."""
    meta: dict[str, Any] = {}
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return meta

    root_tag = root.tag.split("}")[-1].lower()
    if root_tag != "comicinfo":
        return meta

    fields: dict[str, str] = {}
    for el in root:
        local_name = el.tag.split("}")[-1]
        if local_name not in fields and el.text:
            fields[local_name] = el.text.strip()

    def get_text(tag: str) -> str:
        return fields.get(tag, "")

    meta["series"] = get_text("Series")
    meta["title"] = get_text("Title")
    meta["number"] = get_text("Number")
    meta["volume"] = normalize_volume_label(get_text("Volume")) or ""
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


def _extract_zip_comic_info(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> dict[str, Any]:
    """
    Read standard ComicInfo.xml if present, or fall back to inspecting the first small <ComicInfo>
    XML entry inside merged omnibus CBZs (e.g. 'Vol.01 Ch.0001 ...-38.xml').
    """
    exact_info: zipfile.ZipInfo | None = None
    other_xmls: list[zipfile.ZipInfo] = []
    for info in infos:
        if info.is_dir() or (info.flag_bits & 0x1):
            continue
        name = info.filename
        if is_macosx_entry(name):
            continue
        base = posixpath.basename(name.replace("\\", "/"))
        if base.startswith("."):
            continue
        low = base.lower()
        if low == "comicinfo.xml":
            exact_info = info
            break
        if low.endswith(".xml") and info.file_size <= 256 * 1024:
            other_xmls.append(info)

    if exact_info is not None:
        try:
            return parse_comic_info_bytes(zf.read(exact_info))
        except Exception:
            return {}

    if not other_xmls:
        return {}

    other_xmls.sort(key=lambda item: natural_sort_key(item.filename))
    for xml_info in other_xmls[:3]:
        try:
            parsed = parse_comic_info_bytes(zf.read(xml_info))
        except Exception:
            continue
        if not parsed:
            continue
        if len(other_xmls) > 1:
            # Multi-chapter omnibus CBZ: keep series-level metadata only, never adopt ch.1's title/number
            return {
                "series": parsed.get("series", ""),
                "author": parsed.get("author", ""),
                "artist": parsed.get("artist", ""),
                "summary": parsed.get("summary", ""),
                "language": parsed.get("language", ""),
                "tags": parsed.get("tags", []),
                "reading_direction": parsed.get("reading_direction", ""),
                "is_omnibus": True,
                "xml_count": len(other_xmls),
            }
        return parsed
    return {}


def _resolve_fallback_chapter_title(
    *,
    explicit_title: str,
    meta: dict[str, Any],
    resolved_series: str,
    resolved_vol: str | None,
    stem: str,
) -> str:
    if explicit_title.strip():
        return explicit_title.strip()
    if meta.get("title"):
        return str(meta["title"]).strip()
    if meta.get("is_omnibus"):
        return f"{resolved_series} (Omnibus)"
    if resolved_vol:
        return f"{resolved_series} Vol. {resolved_vol}"
    cleaned = _smart_title_case(_strip_trailing_brackets(_normalize_underscores(stem)))
    return cleaned or resolved_series


def fast_archive_fingerprint(path: Path) -> str:
    """
    Fast (< 5 ms even on 2.6 GB files over USB 2.0) content + filename fingerprint for local-import dedup.
    Hashes filename (lowercased), file size, and head + middle + tail 64 KB blocks (tail includes ZIP central dir).
    """
    st = path.stat()
    size = st.st_size
    h = hashlib.sha256()
    h.update(f"local-arch-v1:{path.name.lower()}:{size}:".encode("utf-8"))
    chunk_size = 65536
    with open(path, "rb") as f:
        h.update(f.read(chunk_size))
        if size > chunk_size * 2:
            f.seek(max(0, (size // 2) - (chunk_size // 2)))
            h.update(f.read(chunk_size))
        if size > chunk_size:
            f.seek(max(0, size - chunk_size))
            h.update(f.read(chunk_size))
    return f"local_file:{h.hexdigest()}"


def fast_folder_fingerprint(folder: Path, images: list[Path] | None = None) -> str:
    """Fast metadata fingerprint for a folder of loose manga page images."""
    imgs = images if images is not None else list_sorted_images(folder)
    h = hashlib.sha256()
    h.update(f"local-dir-v1:{folder.parent.name.lower()}/{folder.name.lower()}:{len(imgs)}:".encode("utf-8"))
    for p in imgs:
        st = p.stat()
        h.update(f"{p.name.lower()}:{st.st_size}:{int(st.st_mtime)}|".encode("utf-8"))
    return f"local_dir:{h.hexdigest()}"


def _is_ignored_entry(path: Path) -> bool:
    name = path.name
    if not name or name.startswith("."):
        return True
    low = name.lower()
    if low == "__macosx" or low.endswith(".sdr") or low in {"thumbs.db", "desktop.ini"}:
        return True
    return False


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
    default_chapters_per_volume: int | None = None,
) -> tuple[dict[str, Any], bool]:
    if series_id is not None:
        existing = db.get_series(series_id)
        if not existing:
            raise ValueError(f"Série {series_id} não encontrada.")
        return existing, False
    by_title = db.find_series_by_title(series_title)
    if by_title:
        updates: dict[str, Any] = {}
        if author and not by_title.get("author"):
            updates["author"] = author
        if artist and not by_title.get("artist"):
            updates["artist"] = artist
        if description and not by_title.get("description"):
            updates["description"] = description
        if tags and not by_title.get("tags"):
            updates["tags"] = tags
        if updates:
            by_title = db.update_series(int(by_title["id"]), **updates) or by_title
        return by_title, False
    created = db.create_series(
        title=series_title,
        author=author,
        artist=artist,
        description=description,
        language=language,
        reading_direction=reading_direction,
        tags=tags or [],
        source_info=source_info,
    )
    if default_chapters_per_volume is not None and default_chapters_per_volume >= 1:
        created = db.update_series(int(created["id"]), chapters_per_volume=default_chapters_per_volume) or created
    return created, True


def _maybe_mark_series_as_tankobon(
    db: Database,
    series: dict[str, Any],
    *,
    was_created: bool,
    volume: str | None,
    page_count: int,
) -> dict[str, Any]:
    if was_created and volume and page_count >= TANKOBON_MIN_PAGES:
        return db.update_series(int(series["id"]), chapters_per_volume=1) or series
    return series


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


def _copy_images_to_chapter_dir(
    image_paths: list[Path],
    dest_dir: Path,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
    label: str = "",
) -> tuple[int, int]:
    total_size = 0
    count = 0
    sorted_imgs = sorted(image_paths, key=natural_sort_key)
    total = max(1, len(sorted_imgs))
    last_emit = 0.0
    for idx, src in enumerate(sorted_imgs, start=1):
        if cancel_cb and cancel_cb():
            raise ImportCancelledError("Importação cancelada pelo usuário.")
        ext = src.suffix.lower() or ".png"
        dst = dest_dir / f"{idx:04d}{ext}"
        shutil.copy2(src, dst)
        total_size += dst.stat().st_size
        count += 1
        now = time.monotonic()
        if progress_cb and (idx == 1 or idx == total or idx % 8 == 0 or now - last_emit >= 0.25):
            last_emit = now
            progress_cb(idx, total, f"Copiando {label or dest_dir.name} ({idx}/{total} págs)...")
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
    artist: str = "",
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

    norm_vol = normalize_volume_label(volume)
    series, was_created = _ensure_series(
        db,
        series_id=series_id,
        series_title=series_title,
        author=author,
        artist=artist,
        description=description,
        language=language,
        reading_direction=reading_direction,
        tags=tags,
        source_info=source_name,
    )

    dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{chapter_number}")
    total_size = 0
    try:
        for idx, (orig_name, payload) in enumerate(valid, start=1):
            ext = Path(orig_name).suffix.lower() or ".png"
            out_file = dest_dir / f"{idx:04d}{ext}"
            out_file.write_bytes(payload)
            total_size += len(payload)
    except Exception:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise

    chapter = db.create_chapter(
        series_id=int(series["id"]),
        number=chapter_number,
        folder_path=str(dest_dir),
        page_count=len(valid),
        size_bytes=total_size,
        title=chapter_title,
        volume=norm_vol,
        source_name=source_name,
    )
    series = _maybe_mark_series_as_tankobon(
        db,
        series,
        was_created=was_created,
        volume=norm_vol,
        page_count=len(valid),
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
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
    fallback_series_title: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract all pages from a PDF into clean PNG pages via PyMuPDF (streaming to disk)."""
    try:
        import pymupdf
    except ImportError as exc:
        raise ValueError("PyMuPDF (pymupdf) não está instalado para importar PDFs.") from exc

    doc = pymupdf.open(str(pdf_path))
    try:
        meta = doc.metadata or {}
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError(f"O PDF {pdf_path.name} não possui páginas.")

        stem = pdf_path.stem
        raw_meta_title = str(meta.get("title") or "").strip()
        resolved_series = (
            series_title
            or (infer_series_title_from_stem(raw_meta_title) if raw_meta_title else None)
            or extract_explicit_series_from_stem(stem)
            or fallback_series_title
            or infer_series_title_from_stem(stem)
        )
        resolved_num = chapter_number or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
        resolved_vol = normalize_volume_label(volume or infer_volume_number(stem))
        resolved_author = str(meta.get("author") or "")
        resolved_title = chapter_title or stem

        series, was_created = _ensure_series(
            db,
            series_id=series_id,
            series_title=resolved_series,
            author=resolved_author,
            language=language,
            reading_direction=reading_direction,
            source_info=source_name,
        )
        dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{resolved_num}")
        zoom = dpi / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        total_size = 0
        last_emit = 0.0

        try:
            for idx, page in enumerate(doc, start=1):
                if cancel_cb and cancel_cb():
                    raise ImportCancelledError("Importação cancelada pelo usuário.")
                imgs = page.get_images(full=True)
                written = False
                if len(imgs) == 1:
                    xref = imgs[0][0]
                    base = doc.extract_image(xref)
                    if base and base.get("width", 0) >= 500 and base.get("height", 0) >= 500:
                        ext = str(base.get("ext") or "png").lower()
                        if f".{ext}" in {".png", ".jpg", ".jpeg", ".webp"}:
                            out_p = dest_dir / f"{idx:04d}.{ext}"
                            out_p.write_bytes(base["image"])
                            total_size += len(base["image"])
                            written = True
                if not written:
                    pix = page.get_pixmap(matrix=matrix, alpha=False)
                    raw_png = pix.tobytes("png")
                    (dest_dir / f"{idx:04d}.png").write_bytes(raw_png)
                    total_size += len(raw_png)

                now = time.monotonic()
                if progress_cb and (idx == 1 or idx == total_pages or idx % 5 == 0 or now - last_emit >= 0.25):
                    last_emit = now
                    progress_cb(idx, total_pages, f"Extraindo {pdf_path.name} ({idx}/{total_pages} págs)...")
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            if was_created:
                db.delete_series(int(series["id"]))
            raise
    finally:
        doc.close()

    chapter = db.create_chapter(
        series_id=int(series["id"]),
        number=resolved_num,
        folder_path=str(dest_dir),
        page_count=total_pages,
        size_bytes=total_size,
        title=resolved_title,
        volume=resolved_vol,
        source_name=source_name,
    )
    series = _maybe_mark_series_as_tankobon(
        db, series, was_created=was_created, volume=resolved_vol, page_count=total_pages
    )
    _ensure_cover_from_chapter(settings, db, series, dest_dir)
    return db.get_series(int(series["id"])) or series, chapter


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
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
    fallback_series_title: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract images & optional ComicInfo.xml from a .cb7 (7-Zip) comic archive."""
    try:
        import py7zr
    except ImportError as exc:
        raise ValueError("Pacote py7zr não está instalado para importar arquivos .cb7.") from exc

    meta: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(dir=str(settings.tmp_dir)) as tmp_str:
        tmp_dir = Path(tmp_str)
        if progress_cb:
            progress_cb(0, 100, f"Extraindo {cb7_path.name}...")
        with py7zr.SevenZipFile(cb7_path, mode="r") as archive:
            archive.extractall(path=tmp_dir)
        if cancel_cb and cancel_cb():
            raise ImportCancelledError("Importação cancelada pelo usuário.")

        img_paths: list[Path] = []
        for p in sorted(tmp_dir.rglob("*"), key=natural_sort_key):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.name.lower() == "comicinfo.xml":
                meta = parse_comic_info_bytes(p.read_bytes())
            elif is_image_file(p):
                img_paths.append(p)

        if not img_paths:
            raise ValueError(f"Nenhuma imagem encontrada dentro de {cb7_path.name}.")

        stem = cb7_path.stem
        resolved_series = (
            series_title
            or meta.get("series")
            or extract_explicit_series_from_stem(stem)
            or fallback_series_title
            or infer_series_title_from_stem(stem)
        )
        resolved_num = chapter_number or meta.get("number") or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
        resolved_vol = normalize_volume_label(volume or meta.get("volume") or infer_volume_number(stem))
        resolved_title = _resolve_fallback_chapter_title(
            explicit_title=chapter_title,
            meta=meta,
            resolved_series=resolved_series,
            resolved_vol=resolved_vol,
            stem=stem,
        )

        series, was_created = _ensure_series(
            db,
            series_id=series_id,
            series_title=resolved_series,
            author=meta.get("author", ""),
            artist=meta.get("artist", ""),
            description=meta.get("summary", ""),
            language=meta.get("language") or language,
            reading_direction=meta.get("reading_direction") or reading_direction,
            tags=meta.get("tags"),
            source_info=source_name,
        )
        dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{resolved_num}")
        try:
            page_count, size_bytes = _copy_images_to_chapter_dir(
                img_paths, dest_dir, progress_cb=progress_cb, cancel_cb=cancel_cb, label=cb7_path.name
            )
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            if was_created:
                db.delete_series(int(series["id"]))
            raise

    chapter = db.create_chapter(
        series_id=int(series["id"]),
        number=resolved_num,
        folder_path=str(dest_dir),
        page_count=page_count,
        size_bytes=size_bytes,
        title=resolved_title,
        volume=resolved_vol,
        source_name=source_name,
    )
    series = _maybe_mark_series_as_tankobon(
        db, series, was_created=was_created, volume=resolved_vol, page_count=page_count
    )
    _ensure_cover_from_chapter(settings, db, series, dest_dir)
    return db.get_series(int(series["id"])) or series, chapter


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
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
    fallback_series_title: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Import a .cbr archive (handles misnamed ZIPs natively, or real RARs via 7z/unrar/bsdtar if installed)."""
    extractor = shutil.which("7z") or shutil.which("unrar") or shutil.which("bsdtar")
    if not extractor:
        raise ValueError(
            f"O arquivo {cbr_path.name} está em formato RAR (.cbr). Instale '7-Zip' (7z) ou 'unrar' no PATH para extrair arquivos RAR."
        )

    meta: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(dir=str(settings.tmp_dir)) as tmp_str:
        tmp_dir = Path(tmp_str)
        if progress_cb:
            progress_cb(0, 100, f"Extraindo {cbr_path.name}...")
        exe_name = Path(extractor).name.lower()
        if "7z" in exe_name:
            cmd = [extractor, "x", "-y", f"-o{tmp_dir}", str(cbr_path)]
        elif "unrar" in exe_name:
            cmd = [extractor, "x", "-y", str(cbr_path), str(tmp_dir) + "\\"]
        else:
            cmd = [extractor, "-xf", str(cbr_path), "-C", str(tmp_dir)]
        proc = subprocess.run(cmd, capture_output=True, timeout=180)
        if proc.returncode != 0:
            raise ValueError(f"Falha ao extrair {cbr_path.name}: {proc.stderr.decode('utf-8', errors='replace')[:200]}")
        if cancel_cb and cancel_cb():
            raise ImportCancelledError("Importação cancelada pelo usuário.")

        img_paths: list[Path] = []
        for p in sorted(tmp_dir.rglob("*"), key=natural_sort_key):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.name.lower() == "comicinfo.xml":
                meta = parse_comic_info_bytes(p.read_bytes())
            elif is_image_file(p):
                img_paths.append(p)

        if not img_paths:
            raise ValueError(f"Nenhuma imagem encontrada dentro de {cbr_path.name}.")

        stem = cbr_path.stem
        resolved_series = (
            series_title
            or meta.get("series")
            or extract_explicit_series_from_stem(stem)
            or fallback_series_title
            or infer_series_title_from_stem(stem)
        )
        resolved_num = chapter_number or meta.get("number") or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
        resolved_vol = normalize_volume_label(volume or meta.get("volume") or infer_volume_number(stem))
        resolved_title = _resolve_fallback_chapter_title(
            explicit_title=chapter_title,
            meta=meta,
            resolved_series=resolved_series,
            resolved_vol=resolved_vol,
            stem=stem,
        )

        series, was_created = _ensure_series(
            db,
            series_id=series_id,
            series_title=resolved_series,
            author=meta.get("author", ""),
            artist=meta.get("artist", ""),
            description=meta.get("summary", ""),
            language=meta.get("language") or language,
            reading_direction=meta.get("reading_direction") or reading_direction,
            tags=meta.get("tags"),
            source_info=source_name,
        )
        dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{resolved_num}")
        try:
            page_count, size_bytes = _copy_images_to_chapter_dir(
                img_paths, dest_dir, progress_cb=progress_cb, cancel_cb=cancel_cb, label=cbr_path.name
            )
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            if was_created:
                db.delete_series(int(series["id"]))
            raise

    chapter = db.create_chapter(
        series_id=int(series["id"]),
        number=resolved_num,
        folder_path=str(dest_dir),
        page_count=page_count,
        size_bytes=size_bytes,
        title=resolved_title,
        volume=resolved_vol,
        source_name=source_name,
    )
    series = _maybe_mark_series_as_tankobon(
        db, series, was_created=was_created, volume=resolved_vol, page_count=page_count
    )
    _ensure_cover_from_chapter(settings, db, series, dest_dir)
    return db.get_series(int(series["id"])) or series, chapter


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
    cancel_cb: Callable[[], bool] | None = None,
    fallback_series_title: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Import a .cbz, .zip, .epub, .pdf, .cb7, or .cbr file by streaming its pages to disk in reading order
    (constant ~1 MB RAM even on multi-gigabyte omnibus CBZ archives).
    """
    if cancel_cb and cancel_cb():
        raise ImportCancelledError("Importação cancelada pelo usuário.")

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
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
            fallback_series_title=fallback_series_title,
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
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
            fallback_series_title=fallback_series_title,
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
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
            fallback_series_title=fallback_series_title,
        )

    if not zipfile.is_zipfile(archive_path):
        raise ValueError(f"Arquivo não é um CBZ/ZIP/EPUB/PDF/CB7/CBR válido: {archive_path.name}")

    raw_bubbles = read_embedded_bubbles_json(archive_path)
    has_embedded_bubbles = raw_bubbles is not None

    with zipfile.ZipFile(archive_path, "r") as zf:
        infos = zf.infolist()
        meta = _extract_zip_comic_info(zf, infos)

        image_infos: list[zipfile.ZipInfo] = []
        for info in infos:
            if info.is_dir() or (info.flag_bits & 0x1) or info.file_size <= 0:
                continue
            name = info.filename
            if is_macosx_entry(name) or Path(name).name.startswith("."):
                continue
            ext = posixpath.splitext(name.replace("\\", "/"))[1].lower()
            if (ext in MUPDF_CBZ_EXTENSIONS) if has_embedded_bubbles else is_image_file(name):
                image_infos.append(info)

        if not image_infos:
            raise ValueError(f"Nenhuma imagem encontrada dentro de {archive_path.name}.")

        embedded_bubbles = (
            validate_bubble_map(raw_bubbles, expected_pages=len(image_infos))
            if raw_bubbles is not None
            else None
        )
        if embedded_bubbles is not None:
            image_infos.sort(key=lambda item: mupdf_natcasecmp_key(item.filename))
        else:
            image_infos.sort(key=lambda item: natural_sort_key(item.filename))

        stem = archive_path.stem
        resolved_series = (
            series_title
            or meta.get("series")
            or extract_explicit_series_from_stem(stem)
            or fallback_series_title
            or infer_series_title_from_stem(stem)
        )
        resolved_num = (
            chapter_number
            or meta.get("number")
            or infer_chapter_number(stem, fallback="1", series_title=resolved_series)
        )
        resolved_vol = normalize_volume_label(volume or meta.get("volume") or infer_volume_number(stem))
        resolved_title = _resolve_fallback_chapter_title(
            explicit_title=chapter_title,
            meta=meta,
            resolved_series=resolved_series,
            resolved_vol=resolved_vol,
            stem=stem,
        )
        resolved_lang = meta.get("language") or language
        resolved_dir = meta.get("reading_direction") or reading_direction

        series, was_created = _ensure_series(
            db,
            series_id=series_id,
            series_title=resolved_series,
            author=meta.get("author", ""),
            artist=meta.get("artist", ""),
            description=meta.get("summary", ""),
            language=resolved_lang,
            reading_direction=resolved_dir,
            tags=meta.get("tags"),
            source_info=source_name,
        )
        dest_dir = _allocate_chapter_dir(settings, int(series["id"]), f"ch_{resolved_num}")
        total_pages = len(image_infos)
        total_size = 0
        last_emit = 0.0

        try:
            for idx, info in enumerate(image_infos, start=1):
                if cancel_cb and cancel_cb():
                    raise ImportCancelledError("Importação cancelada pelo usuário.")
                ext = posixpath.splitext(info.filename.replace("\\", "/"))[1].lower() or ".png"
                out_file = dest_dir / f"{idx:04d}{ext}"
                with zf.open(info, "r") as src_stream, open(out_file, "wb") as dst_stream:
                    shutil.copyfileobj(src_stream, dst_stream, length=65536)
                total_size += out_file.stat().st_size

                now = time.monotonic()
                if progress_cb and (idx == 1 or idx == total_pages or idx % 10 == 0 or now - last_emit >= 0.25):
                    last_emit = now
                    progress_cb(
                        idx,
                        total_pages,
                        f"Extraindo {archive_path.name} ({idx}/{total_pages} págs)...",
                    )
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            if was_created:
                db.delete_series(int(series["id"]))
            raise

    chapter = db.create_chapter(
        series_id=int(series["id"]),
        number=resolved_num,
        folder_path=str(dest_dir),
        page_count=total_pages,
        size_bytes=total_size,
        title=resolved_title,
        volume=resolved_vol,
        source_name=source_name,
    )
    series = _maybe_mark_series_as_tankobon(
        db, series, was_created=was_created, volume=resolved_vol, page_count=total_pages
    )
    _ensure_cover_from_chapter(settings, db, series, dest_dir)
    if embedded_bubbles is not None and chapter["page_count"] == total_pages:
        save_bubble_map_atomic(Path(chapter["folder_path"]) / "bubbles.json", embedded_bubbles)
    return db.get_series(int(series["id"])) or series, chapter


# ---- Smart Multi-Series Local Discovery & Inspection ----


@dataclass
class _DiscoveredItem:
    kind: str  # "archive" | "dir"
    path: Path
    series_title: str
    chapter_number: str
    volume: str | None
    chapter_title: str
    author: str
    page_count: int
    size_bytes: int
    fingerprint: str
    is_duplicate: bool
    source_tag: str
    images: list[Path] | None = None
    fallback_series_title: str | None = None
    explicit_series_override: bool = False


def _inspect_archive_quick(archive_path: Path) -> dict[str, Any]:
    """Read archive size, page count, ComicInfo metadata, and fast fingerprint without extracting images."""
    size_bytes = archive_path.stat().st_size
    fp = fast_archive_fingerprint(archive_path)
    meta: dict[str, Any] = {}
    page_count = 0
    source_tag = "Nome do arquivo"
    suffix = archive_path.suffix.lower()

    if suffix in {".cbz", ".zip", ".epub"} or (suffix == ".cbr" and zipfile.is_zipfile(archive_path)):
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                infos = zf.infolist()
                meta = _extract_zip_comic_info(zf, infos)
                if meta.get("series") or meta.get("title"):
                    source_tag = "ComicInfo (Omnibus)" if meta.get("is_omnibus") else "ComicInfo.xml"
                for info in infos:
                    if info.is_dir() or (info.flag_bits & 0x1) or info.file_size <= 0:
                        continue
                    name = info.filename
                    if is_macosx_entry(name) or Path(name).name.startswith("."):
                        continue
                    if is_image_file(name):
                        page_count += 1
        except Exception:
            pass
    elif suffix == ".pdf":
        try:
            import pymupdf

            doc = pymupdf.open(str(archive_path))
            try:
                page_count = len(doc)
                pdf_meta = doc.metadata or {}
                if pdf_meta.get("title"):
                    meta["series"] = infer_series_title_from_stem(str(pdf_meta["title"]))
                    source_tag = "Metadados PDF"
                if pdf_meta.get("author"):
                    meta["author"] = str(pdf_meta["author"])
            finally:
                doc.close()
        except Exception:
            pass
    elif suffix == ".cb7":
        try:
            import py7zr

            with py7zr.SevenZipFile(archive_path, mode="r") as archive:
                names = archive.getnames()
                page_count = sum(1 for n in names if is_image_file(n) and not Path(n).name.startswith("."))
        except Exception:
            pass

    return {
        "meta": meta,
        "page_count": page_count,
        "size_bytes": size_bytes,
        "fingerprint": fp,
        "source_tag": source_tag,
    }


def _discover_local_items(
    db: Database,
    target: Path,
    *,
    series_id: int | None = None,
    series_title: str | None = None,
    chapter_number: str | None = None,
    volume: str | None = None,
    selected_paths: list[str] | None = None,
) -> tuple[str, list[_DiscoveredItem]]:
    """
    Discover archives & image chapter folders under `target` (supporting single files, image folders,
    single-series folders, flat multi-series folders like Kindle's `mangas/`, and nested series subfolders).
    """
    selected_norm: set[str] | None = (
        {str(Path(p).expanduser().resolve()).lower() for p in selected_paths}
        if selected_paths is not None
        else None
    )

    def _is_selected(p: Path) -> bool:
        if selected_norm is None:
            return True
        return str(p.resolve()).lower() in selected_norm
    forced_series: str | None = None
    if series_id is not None:
        existing = db.get_series(series_id)
        if not existing:
            raise ValueError(f"Série {series_id} não encontrada.")
        forced_series = existing["title"]
    elif series_title and series_title.strip():
        forced_series = series_title.strip()

    explicit_override = forced_series is not None

    def _build_archive_item(
        arch: Path,
        *,
        fallback_series: str,
        seq_fallback: int,
        use_explicit_ch_vol: bool,
    ) -> _DiscoveredItem:
        info = _inspect_archive_quick(arch)
        meta = info["meta"]
        stem = arch.stem
        resolved_series = (
            forced_series
            or meta.get("series")
            or extract_explicit_series_from_stem(stem)
            or fallback_series
            or infer_series_title_from_stem(stem)
        )
        ch_num = (
            (chapter_number if use_explicit_ch_vol and chapter_number else None)
            or meta.get("number")
            or infer_chapter_number(stem, fallback=str(seq_fallback), series_title=resolved_series)
        )
        vol = normalize_volume_label(
            (volume if use_explicit_ch_vol and volume else None)
            or meta.get("volume")
            or infer_volume_number(stem)
        )
        ch_title = _resolve_fallback_chapter_title(
            explicit_title="",
            meta=meta,
            resolved_series=resolved_series,
            resolved_vol=vol,
            stem=stem,
        )
        is_dup = db.has_active_imported_hash(info["fingerprint"])
        return _DiscoveredItem(
            kind="archive",
            path=arch,
            series_title=resolved_series,
            chapter_number=ch_num,
            volume=vol,
            chapter_title=ch_title,
            author=meta.get("author", ""),
            page_count=int(info["page_count"] or 0),
            size_bytes=int(info["size_bytes"] or 0),
            fingerprint=info["fingerprint"],
            is_duplicate=is_dup,
            source_tag=info["source_tag"],
            fallback_series_title=fallback_series,
            explicit_series_override=explicit_override,
        )

    def _build_image_dir_item(
        folder: Path,
        images: list[Path],
        *,
        resolved_series: str,
        seq_fallback: int,
        use_explicit_ch_vol: bool,
    ) -> _DiscoveredItem:
        ch_num = (
            (chapter_number if use_explicit_ch_vol and chapter_number else None)
            or infer_chapter_number(folder.name, fallback=str(seq_fallback), series_title=resolved_series)
        )
        vol = normalize_volume_label(
            (volume if use_explicit_ch_vol and volume else None) or infer_volume_number(folder.name)
        )
        size_bytes = sum(p.stat().st_size for p in images)
        fp = fast_folder_fingerprint(folder, images)
        is_dup = db.has_active_imported_hash(fp)
        return _DiscoveredItem(
            kind="dir",
            path=folder,
            series_title=resolved_series,
            chapter_number=ch_num,
            volume=vol,
            chapter_title=folder.name,
            author="",
            page_count=len(images),
            size_bytes=size_bytes,
            fingerprint=fp,
            is_duplicate=is_dup,
            source_tag="Pasta de imagens",
            images=images,
            fallback_series_title=resolved_series,
            explicit_series_override=explicit_override,
        )

    # Case 1: Single archive file
    if target.is_file():
        parent_fallback = (
            target.parent.name
            if target.parent.name and target.parent.name.lower() not in _GENERIC_CONTAINER_NAMES
            else infer_series_title_from_stem(target.stem)
        )
        item = _build_archive_item(
            target,
            fallback_series=parent_fallback,
            seq_fallback=1,
            use_explicit_ch_vol=True,
        )
        return "file", [item]

    # Case 2: Directory directly containing page images
    direct_images = list_sorted_images(target)
    if direct_images:
        has_ch_hint = bool(_EXPLICIT_CHAPTER_RE.search(target.name) or _EXPLICIT_VOL_RE.search(target.name))
        resolved_series = forced_series or (target.parent.name if has_ch_hint else target.name)
        item = _build_image_dir_item(
            target,
            direct_images,
            resolved_series=resolved_series,
            seq_fallback=1,
            use_explicit_ch_vol=True,
        )
        return "images_dir", [item]

    # Case 3: Directory with archives and/or nested series/chapter subfolders (up to depth 3)
    items: list[_DiscoveredItem] = []

    def _walk_dir(current: Path, depth: int) -> None:
        if depth > 3:
            return
        seq_in_dir = 1
        try:
            entries = sorted(current.iterdir(), key=natural_sort_key)
        except OSError:
            return

        for child in entries:
            if _is_ignored_entry(child):
                continue
            if child.is_file() and child.suffix.lower() in ARCHIVE_EXTENSIONS:
                if not _is_selected(child):
                    seq_in_dir += 1
                    continue
                fallback = current.name
                items.append(
                    _build_archive_item(
                        child,
                        fallback_series=fallback,
                        seq_fallback=seq_in_dir,
                        use_explicit_ch_vol=False,
                    )
                )
                seq_in_dir += 1
            elif child.is_dir():
                sub_images = list_sorted_images(child)
                if sub_images:
                    if not _is_selected(child):
                        seq_in_dir += 1
                        continue
                    if forced_series:
                        resolved_series = forced_series
                    elif (
                        current.name.lower() in _GENERIC_CONTAINER_NAMES
                        and not _PURE_CH_OR_VOL_RE.match(_normalize_underscores(child.name))
                    ):
                        resolved_series = _smart_title_case(child.name)
                    else:
                        resolved_series = current.name
                    items.append(
                        _build_image_dir_item(
                            child,
                            sub_images,
                            resolved_series=resolved_series,
                            seq_fallback=seq_in_dir,
                            use_explicit_ch_vol=False,
                        )
                    )
                    seq_in_dir += 1
                else:
                    _walk_dir(child, depth + 1)

    _walk_dir(target, 0)

    distinct_series = {it.series_title.lower() for it in items}
    dir_kind = "multi_series_dir" if len(distinct_series) > 1 else "single_series_dir"
    return dir_kind, items


def inspect_local_path(
    db: Database,
    raw_path: str,
    *,
    series_id: int | None = None,
    series_title: str | None = None,
    chapter_number: str | None = None,
    volume: str | None = None,
) -> dict[str, Any]:
    """Fast read-only scan of a local file or folder showing detected series, volumes, sizes, and duplicates."""
    target = Path(raw_path).expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Caminho não encontrado: {target}")

    kind, items = _discover_local_items(
        db,
        target,
        series_id=series_id,
        series_title=series_title,
        chapter_number=chapter_number,
        volume=volume,
    )
    if not items:
        raise ValueError(f"Nenhuma imagem ou arquivo CBZ/ZIP/CB7/CBR/EPUB/PDF encontrado em {target}.")

    groups_map: dict[str, dict[str, Any]] = {}
    for it in items:
        key = it.series_title.lower()
        if key not in groups_map:
            existing = db.get_series(series_id) if series_id is not None else db.find_series_by_title(it.series_title)
            groups_map[key] = {
                "series_title": existing["title"] if existing else it.series_title,
                "author": (existing.get("author") if existing else "") or it.author,
                "existing_series_id": int(existing["id"]) if existing else None,
                "file_count": 0,
                "new_count": 0,
                "duplicate_count": 0,
                "total_size_bytes": 0,
                "new_size_bytes": 0,
                "total_pages": 0,
                "items": [],
            }
        grp = groups_map[key]
        if not grp["author"] and it.author:
            grp["author"] = it.author
        grp["file_count"] += 1
        grp["total_size_bytes"] += it.size_bytes
        grp["total_pages"] += it.page_count
        if it.is_duplicate:
            grp["duplicate_count"] += 1
        else:
            grp["new_count"] += 1
            grp["new_size_bytes"] += it.size_bytes
        grp["items"].append(
            {
                "path": str(it.path),
                "name": it.path.name,
                "kind": it.kind,
                "chapter_number": it.chapter_number,
                "volume": it.volume,
                "chapter_title": it.chapter_title,
                "page_count": it.page_count,
                "size_bytes": it.size_bytes,
                "is_duplicate": it.is_duplicate,
                "source_tag": it.source_tag,
            }
        )

    series_groups = sorted(groups_map.values(), key=lambda g: natural_sort_key(g["series_title"]))
    for grp in series_groups:
        grp["items"].sort(key=lambda x: natural_sort_key(x["name"]))

    total_files = len(items)
    dup_files = sum(1 for it in items if it.is_duplicate)
    new_files = total_files - dup_files
    return {
        "path": str(target),
        "name": target.name,
        "kind": kind,
        "series_count": len(series_groups),
        "total_files": total_files,
        "new_files": new_files,
        "duplicate_files": dup_files,
        "total_size_bytes": sum(it.size_bytes for it in items),
        "new_size_bytes": sum(it.size_bytes for it in items if not it.is_duplicate),
        "series_groups": series_groups,
    }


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
    selected_paths: list[str] | None = None,
    skip_duplicates: bool = True,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """
    Import a local CBZ/ZIP/CB7/CBR/EPUB/PDF file, a folder of images, a single-series folder,
    or a multi-series root folder (e.g., Kindle's `mangas/` directory) with smart series detection,
    deduplication, streaming extraction, byte-weighted progress, and cancellation support.
    """
    target = Path(raw_path).expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Caminho não encontrado: {target}")

    if progress_cb:
        progress_cb(0, 100, f"Analisando {target.name}...")

    kind, discovered = _discover_local_items(
        db,
        target,
        series_id=series_id,
        series_title=series_title,
        chapter_number=chapter_number,
        volume=volume,
        selected_paths=selected_paths,
    )
    if not discovered:
        if selected_paths is not None:
            raise ValueError("Nenhum arquivo selecionado para importar.")
        raise ValueError(f"Nenhuma imagem ou arquivo CBZ/ZIP/CB7/CBR/EPUB/PDF encontrado em {target}.")

    # Ensure single-file/direct-image target also honors selected_paths when provided
    if selected_paths is not None:
        selected_norm = {str(Path(p).expanduser().resolve()).lower() for p in selected_paths}
        discovered = [it for it in discovered if str(it.path.resolve()).lower() in selected_norm]
        if not discovered:
            raise ValueError("Nenhum arquivo selecionado para importar.")

    to_import: list[_DiscoveredItem] = []
    skipped_items: list[_DiscoveredItem] = []
    for it in discovered:
        if skip_duplicates and it.is_duplicate:
            skipped_items.append(it)
        else:
            to_import.append(it)

    if not to_import:
        # Everything was already imported — return clean no-op summary without error
        fallback_ser: dict[str, Any] | None = None
        if series_id is not None:
            fallback_ser = db.get_series(series_id)
        if not fallback_ser and skipped_items:
            fallback_ser = db.find_series_by_title(skipped_items[0].series_title)
        if progress_cb:
            progress_cb(100, 100, f"Todos os {len(skipped_items)} arquivo(s) já estavam na biblioteca.")
        return {
            "series": fallback_ser,
            "chapters": [],
            "series_list": [fallback_ser] if fallback_ser else [],
            "series_count": 1 if fallback_ser else 0,
            "skipped_count": len(skipped_items),
            "errors": [],
        }

    total_bytes = max(1, sum(max(1024, it.size_bytes) for it in to_import))
    bytes_done_before = 0
    total_count = len(to_import)

    imported_chapters: list[dict[str, Any]] = []
    series_by_id: dict[int, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []

    for idx, item in enumerate(to_import, start=1):
        if cancel_cb and cancel_cb():
            raise ImportCancelledError("Importação cancelada pelo usuário.")

        item_weight = max(1024, item.size_bytes)
        prefix = f"[{idx}/{total_count}] " if total_count > 1 else ""

        def _item_progress(sub_done: int, sub_total: int, sub_msg: str, _base=bytes_done_before, _w=item_weight, _p=prefix) -> None:
            if not progress_cb:
                return
            frac = min(1.0, max(0.0, sub_done / max(1, sub_total)))
            overall = min(total_bytes, _base + int(_w * frac))
            progress_cb(overall, total_bytes, f"{_p}{sub_msg}")

        if progress_cb:
            progress_cb(bytes_done_before, total_bytes, f"{prefix}Importando {item.path.name}...")

        try:
            if item.kind == "dir" and item.images:
                ser, was_created = _ensure_series(
                    db,
                    series_id=series_id,
                    series_title=item.series_title,
                    language=language,
                    reading_direction=reading_direction,
                    source_info="local",
                )
                dest_dir = _allocate_chapter_dir(settings, int(ser["id"]), f"ch_{item.chapter_number}")
                try:
                    page_count, size_bytes = _copy_images_to_chapter_dir(
                        item.images,
                        dest_dir,
                        progress_cb=_item_progress,
                        cancel_cb=cancel_cb,
                        label=item.path.name,
                    )
                except Exception:
                    shutil.rmtree(dest_dir, ignore_errors=True)
                    if was_created:
                        db.delete_series(int(ser["id"]))
                    raise
                ch = db.create_chapter(
                    series_id=int(ser["id"]),
                    number=item.chapter_number,
                    folder_path=str(dest_dir),
                    page_count=page_count,
                    size_bytes=size_bytes,
                    title=item.chapter_title,
                    volume=item.volume,
                    source_name="local",
                )
                ser = _maybe_mark_series_as_tankobon(
                    db, ser, was_created=was_created, volume=item.volume, page_count=page_count
                )
                _ensure_cover_from_chapter(settings, db, ser, dest_dir)
                ser = db.get_series(int(ser["id"])) or ser
            else:
                explicit_single = kind == "file"
                ser, ch = import_archive_file(
                    settings,
                    db,
                    item.path,
                    series_id=series_id,
                    series_title=(item.series_title if item.explicit_series_override else None),
                    chapter_number=(chapter_number if explicit_single and chapter_number else None),
                    volume=(volume if explicit_single and volume else None),
                    source_name="local",
                    language=language,
                    reading_direction=reading_direction,
                    progress_cb=_item_progress,
                    cancel_cb=cancel_cb,
                    fallback_series_title=item.fallback_series_title or item.series_title,
                )

            db.record_imported_hash(item.fingerprint, str(item.path), int(ser["id"]), int(ch["id"]))
            series_by_id[int(ser["id"])] = db.get_series(int(ser["id"])) or ser
            imported_chapters.append(ch)
        except ImportCancelledError:
            raise
        except Exception as exc:
            if total_count == 1:
                raise
            errors.append({"file": item.path.name, "error": str(exc)})

        bytes_done_before += item_weight
        if progress_cb:
            progress_cb(
                min(total_bytes, bytes_done_before),
                total_bytes,
                f"{prefix}Concluído: {item.path.name}",
            )

    if not imported_chapters and not skipped_items:
        err_msg = errors[0]["error"] if errors else f"Nenhuma imagem ou arquivo válido encontrado em {target}."
        raise ValueError(err_msg)

    refreshed_series = [db.get_series(sid) or s for sid, s in series_by_id.items()]
    primary_series = refreshed_series[0] if refreshed_series else None

    if progress_cb:
        progress_cb(total_bytes, total_bytes, f"Importação finalizada ({len(imported_chapters)} capítulo(s)).")

    return {
        "series": primary_series,
        "chapters": imported_chapters,
        "series_list": refreshed_series,
        "series_count": len(refreshed_series),
        "skipped_count": len(skipped_items),
        "errors": errors,
    }
