from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from komahub.config import Settings
from komahub.db import Database
from komahub.services.bubbles_core import sidecar_path_for_cbz
from komahub.services.converter import sanitize_filename
from komahub.services.imaging import list_sorted_images, natural_sort_key
from komahub.services.importer import (
    ARCHIVE_EXTENSIONS,
    fast_archive_fingerprint,
    import_archive_file,
    import_local_path,
)


def scan_watch_folder(
    settings: Settings,
    db: Database,
    folder_path: str | None = None,
) -> dict[str, Any]:
    """
    Scan watch folder (default: data/watch/) and automatically import new CBZ/ZIP/EPUB
    files or series/chapter folders using the same active deduplication fingerprints as Local Import.
    """
    watch_dir = Path(folder_path).expanduser().resolve() if folder_path else settings.watch_dir
    watch_dir.mkdir(parents=True, exist_ok=True)

    imported: list[dict[str, Any]] = []
    skipped = 0
    errors: list[dict[str, str]] = []

    for entry in sorted(watch_dir.iterdir(), key=natural_sort_key):
        if entry.name.startswith("."):
            continue

        if entry.is_file() and entry.suffix.lower() in ARCHIVE_EXTENSIONS:
            fp = fast_archive_fingerprint(entry)
            if db.has_active_imported_hash(fp):
                skipped += 1
                continue
            try:
                series, chapter = import_archive_file(settings, db, entry, source_name="watch")
                db.record_imported_hash(fp, str(entry), int(series["id"]), int(chapter["id"]))
                imported.append(
                    {
                        "source": entry.name,
                        "series_id": int(series["id"]),
                        "series_title": series["title"],
                        "chapters_imported": 1,
                        "chapter_ids": [int(chapter["id"])],
                    }
                )
            except Exception as exc:
                errors.append({"source": entry.name, "error": str(exc)})

        elif entry.is_dir():
            has_content = bool(list_sorted_images(entry)) or any(
                c.is_dir() or (c.is_file() and c.suffix.lower() in ARCHIVE_EXTENSIONS)
                for c in entry.iterdir()
            )
            if not has_content:
                continue
            try:
                res = import_local_path(settings, db, str(entry), skip_duplicates=True)
                chapters = res.get("chapters") or []
                if not chapters:
                    if res.get("skipped_count"):
                        skipped += int(res["skipped_count"])
                    continue
                by_series: dict[int, list[int]] = {}
                for ch in chapters:
                    by_series.setdefault(int(ch["series_id"]), []).append(int(ch["id"]))
                series_map = {
                    int(s["id"]): s for s in (res.get("series_list") or []) if isinstance(s, dict) and s.get("id")
                }
                if res.get("series") and isinstance(res["series"], dict):
                    series_map.setdefault(int(res["series"]["id"]), res["series"])
                for sid, cids in by_series.items():
                    ser = series_map.get(sid) or db.get_series(sid) or {"id": sid, "title": entry.name}
                    imported.append(
                        {
                            "source": entry.name,
                            "series_id": sid,
                            "series_title": ser["title"],
                            "chapters_imported": len(cids),
                            "chapter_ids": cids,
                        }
                    )
            except Exception as exc:
                errors.append({"source": entry.name, "error": str(exc)})

    return {
        "watch_dir": str(watch_dir),
        "imported_count": len(imported),
        "skipped_count": skipped,
        "imported": imported,
        "errors": errors,
    }


def copy_exports_to_destination(
    db: Database,
    export_ids: list[int],
    destination_dir: Path,
) -> dict[str, Any]:
    """Copy exported volumes/files directly to a plugged-in USB e-reader or local sync directory."""
    dest = Path(destination_dir).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)

    copied: list[dict[str, Any]] = []
    total_bytes = 0

    for eid in export_ids:
        exp = db.get_export(eid)
        if not exp:
            continue
        src = Path(exp["file_path"])
        if not src.exists():
            continue
        series_folder = sanitize_filename(exp.get("series_title") or "Manga")
        out_dir = dest / series_folder
        out_dir.mkdir(parents=True, exist_ok=True)
        dst_file = out_dir / src.name
        shutil.copy2(src, dst_file)
        sidecar = sidecar_path_for_cbz(src)
        if sidecar.is_file():
            shutil.copy2(sidecar, out_dir / sidecar.name)
        size = dst_file.stat().st_size
        total_bytes += size
        copied.append(
            {
                "export_id": eid,
                "title": exp["title"],
                "destination": str(dst_file),
                "size_bytes": size,
            }
        )

    if not copied:
        raise ValueError("Nenhuma exportação válida encontrada para copiar.")

    return {
        "destination_dir": str(dest),
        "copied_count": len(copied),
        "total_bytes": total_bytes,
        "files": copied,
    }
