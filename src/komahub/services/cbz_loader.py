from __future__ import annotations

import io
import json
import os
import posixpath
import re
import shutil
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

# Exact 21 image extensions supported by MuPDF/KOReader libwrap-mupdf.so for CBZ archives.
MUPDF_CBZ_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
        ".pnm",
        ".pgm",
        ".ppm",
        ".pbm",
        ".pam",
        ".j2k",
        ".jp2",
        ".jpx",
        ".jxr",
        ".hdp",
        ".wdp",
        ".jb2",
        ".jbig2",
    }
)

_EMBEDDED_FILENAME = "KomaBubbles.json"
_EMBEDDED_LOWER = _EMBEDDED_FILENAME.lower()
_MAX_EMBEDDED_JSON_BYTES = 64 * 1024 * 1024
_DIGIT_RUN_RE = re.compile(r"[0-9]+")


def _ascii_lower(ch: str) -> str:
    return chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch


def _normalize_entry_name(name: str) -> str:
    return name.replace("\\", "/")


def is_macosx_entry(name: str) -> bool:
    """Return True if a ZIP entry resides inside a __MACOSX metadata folder."""
    norm = _normalize_entry_name(name).lstrip("/")
    return any(part.upper() == "__MACOSX" for part in norm.split("/") if part)


def _is_encrypted(info: zipfile.ZipInfo) -> bool:
    return bool(info.flag_bits & 0x1)


def mupdf_natcasecmp_key(name: str) -> tuple:
    """Return a total-order sort key matching MuPDF's fz_strnatcasecmp."""
    tokens: list[tuple[int, int, str]] = []
    pos = 0
    length = len(name)
    while pos < length:
        ch = name[pos]
        if "0" <= ch <= "9":
            match = _DIGIT_RUN_RE.match(name, pos)
            assert match is not None
            stripped = match.group(0).lstrip("0")
            # Anchor numeric runs at ord('0') (48) so non-digit ASCII ordering (e.g. '-' < '0' < '_') holds.
            tokens.append((48, len(stripped), stripped))
            pos = match.end()
        else:
            tokens.append((ord(_ascii_lower(ch)), 0, ""))
            pos += 1
    ascii_lower = "".join(_ascii_lower(ch) for ch in name)
    return (tuple(tokens), ascii_lower, name)


def list_cbz_image_entries(cbz_path: Path) -> list[str]:
    """List readable image entries inside a CBZ archive in MuPDF natural order."""
    try:
        with zipfile.ZipFile(cbz_path, "r") as zf:
            entries = [
                info.filename
                for info in zf.infolist()
                if not info.is_dir()
                and not _is_encrypted(info)
                and not is_macosx_entry(info.filename)
                and posixpath.splitext(_normalize_entry_name(info.filename))[1].lower()
                in MUPDF_CBZ_EXTENSIONS
            ]
    except (zipfile.BadZipFile, RuntimeError, zlib.error) as exc:
        raise ValueError(f"Invalid CBZ archive '{cbz_path}': {exc}") from exc

    entries.sort(key=mupdf_natcasecmp_key)
    return entries


def open_cbz_page_image(zf: zipfile.ZipFile, entry_name: str) -> Image.Image:
    """Decode a CBZ entry as an RGB Pillow image, raising ValueError on corrupt or encrypted data."""
    try:
        info = zf.getinfo(entry_name)
        if _is_encrypted(info):
            raise ValueError(f"Encrypted CBZ entry cannot be decoded: '{entry_name}'")
        raw = zf.read(entry_name)
        with Image.open(io.BytesIO(raw)) as img:
            return img.convert("RGB")
    except (RuntimeError, zipfile.BadZipFile, zlib.error, OSError, UnidentifiedImageError) as exc:
        raise ValueError(f"Failed to decode CBZ image '{entry_name}': {exc}") from exc


def read_embedded_bubbles_json(cbz_path: Path) -> dict[str, Any] | None:
    """Read embedded KomaBubbles.json from a CBZ (root first, then non-__MACOSX subfolder)."""
    try:
        with zipfile.ZipFile(cbz_path, "r") as zf:
            root_match: zipfile.ZipInfo | None = None
            subfolder_matches: list[zipfile.ZipInfo] = []
            for info in zf.infolist():
                if info.is_dir() or _is_encrypted(info) or is_macosx_entry(info.filename):
                    continue
                norm = _normalize_entry_name(info.filename).lstrip("/")
                if posixpath.basename(norm).lower() != _EMBEDDED_LOWER:
                    continue
                if "/" not in norm:
                    root_match = info
                    break
                subfolder_matches.append(info)

            target = root_match
            if target is None and subfolder_matches:
                subfolder_matches.sort(key=lambda item: mupdf_natcasecmp_key(item.filename))
                target = subfolder_matches[0]
            if target is None:
                return None
            if target.file_size > _MAX_EMBEDDED_JSON_BYTES:
                return None

            with zf.open(target, "r") as stream:
                raw = stream.read(_MAX_EMBEDDED_JSON_BYTES + 1)
            if len(raw) > _MAX_EMBEDDED_JSON_BYTES:
                return None
            parsed = json.loads(raw.decode("utf-8-sig"))
            return parsed if isinstance(parsed, dict) else None
    except (zipfile.BadZipFile, OSError, RuntimeError, zlib.error, UnicodeDecodeError, json.JSONDecodeError):
        return None


def write_embedded_bubbles_json_atomic(cbz_path: Path, payload: dict[str, Any]) -> None:
    """Atomically write root KomaBubbles.json into a CBZ while streaming all other entries untouched."""
    target_path = Path(cbz_path)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp_path: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
        with zipfile.ZipFile(target_path, "r") as src, zipfile.ZipFile(tmp_path, "w") as dst:
            for item in src.infolist():
                norm = _normalize_entry_name(item.filename)
                if posixpath.basename(norm).lower() == _EMBEDDED_LOWER:
                    continue
                if _is_encrypted(item):
                    raise ValueError(
                        f"Cannot rewrite CBZ containing encrypted entry: '{item.filename}'"
                    )
                new_info = zipfile.ZipInfo(filename=item.filename, date_time=item.date_time)
                new_info.compress_type = item.compress_type
                new_info.external_attr = item.external_attr
                new_info.create_system = item.create_system
                new_info.comment = item.comment
                if item.is_dir():
                    dst.writestr(new_info, b"")
                else:
                    with src.open(item, "r") as reader, dst.open(new_info, "w") as writer:
                        shutil.copyfileobj(reader, writer, length=1024 * 1024)

            dst.writestr(_EMBEDDED_FILENAME, encoded, compress_type=zipfile.ZIP_DEFLATED)

        os.replace(tmp_path, target_path)
    except (zipfile.BadZipFile, RuntimeError, zlib.error) as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise ValueError(f"Invalid CBZ archive '{target_path}': {exc}") from exc
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
