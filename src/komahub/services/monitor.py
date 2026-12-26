from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any, Callable

import httpx

from komahub.config import Settings
from komahub.connectors.base import BaseConnector
from komahub.connectors.registry import ConnectorRegistry
from komahub.db import Database
from komahub.models import ConnectorImportRequest
from komahub.services.health import _canonical_chapter_num
from komahub.services.imaging import make_cover_thumbnail
from komahub.services.importer import (
    ImportCancelledError,
    import_archive_file,
    import_image_bytes_as_chapter,
    infer_chapter_number,
)
from komahub.services.opds_client import browse_opds_url


async def check_watch_updates(
    db: Database,
    registry: ConnectorRegistry,
    watch_id: int,
) -> dict[str, Any]:
    """Compare a monitored series' local chapters against its decoupled Plugin or OPDS source."""
    watch = db.get_series_watch(watch_id)
    if not watch:
        raise ValueError(f"Monitor {watch_id} não encontrado.")

    series_id = int(watch["series_id"])
    local_chapters = db.list_chapters(series_id)
    local_nums = {_canonical_chapter_num(c["number"]) for c in local_chapters}
    local_titles = {str(c.get("title") or "").strip().lower() for c in local_chapters if c.get("title")}

    new_chapters: list[dict[str, Any]] = []
    latest_remote = ""

    if watch["source_type"] == "plugin":
        conn = registry.get(watch["source_id"])
        if not conn:
            raise ValueError(f"Conector '{watch['source_id']}' não encontrado.")
        remote_list = await conn.list_chapters(watch["work_id"])
        if remote_list:
            latest_remote = str(remote_list[-1].number)
        for rc in remote_list:
            cnum = _canonical_chapter_num(rc.number)
            if cnum not in local_nums and rc.title.strip().lower() not in local_titles:
                new_chapters.append(rc.model_dump())

    elif watch["source_type"] == "opds":
        username = ""
        password = ""
        if str(watch["source_id"]).isdigit():
            feed = db.get_opds_feed(int(watch["source_id"]))
            if feed:
                username = feed.get("username") or ""
                password = feed.get("password") or ""
        browse = await browse_opds_url(watch["work_id"], username=username, password=password)
        for entry in browse.entries:
            if not entry.acquisition_links:
                continue
            inferred = infer_chapter_number(entry.title, fallback="", series_title=watch.get("series_title"))
            cnum = _canonical_chapter_num(inferred) if inferred else ""
            latest_remote = inferred or entry.title
            if (cnum and cnum not in local_nums) or (not cnum and entry.title.strip().lower() not in local_titles):
                new_chapters.append(
                    {
                        "chapter_id": entry.acquisition_links[0].href,
                        "number": inferred or "1",
                        "title": entry.title,
                        "download_url": entry.acquisition_links[0].href,
                    }
                )

    updated = db.update_series_watch_result(watch_id, latest_remote, new_chapters)
    return updated or watch


async def check_all_watches(db: Database, registry: ConnectorRegistry) -> dict[str, Any]:
    watches = db.list_series_watches()
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for w in watches:
        try:
            res = await check_watch_updates(db, registry, int(w["id"]))
            results.append(res)
        except Exception as exc:
            errors.append({"watch_id": w["id"], "series_title": w.get("series_title", ""), "error": str(exc)})

    return {
        "checked_count": len(results),
        "total_new_chapters": sum(int(r.get("new_chapters_count") or 0) for r in results),
        "watches": results,
        "errors": errors,
    }


async def import_connector_chapters(
    settings: Settings,
    db: Database,
    conn: BaseConnector,
    payload: ConnectorImportRequest,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
    retries: int = 2,
) -> dict[str, Any]:
    """Download chapters from a connector plugin (with retries, isolated temp files, and optional cancel/progress)."""
    imported_chapters: list[dict[str, Any]] = []
    final_series: dict[str, Any] | None = None
    source_label = f"plugin:{conn.manifest.id}"
    total_ch = len(payload.chapters)

    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
        for idx, ch_item in enumerate(payload.chapters, start=1):
            if cancel_cb and cancel_cb():
                raise ImportCancelledError("Importação cancelada pelo usuário.")
            if progress_cb:
                progress_cb(idx - 1, total_ch, f"Baixando Cap. {ch_item.number} ({idx}/{total_ch})...")

            last_exc: Exception | None = None
            dl = None
            for attempt in range(max(1, retries + 1)):
                try:
                    dl = await conn.fetch_chapter(payload.work_id, ch_item.chapter_id)
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt < retries:
                        await asyncio.sleep(0.5 * (attempt + 1))
            if last_exc is not None or dl is None:
                raise last_exc or RuntimeError(f"Falha ao obter capítulo {ch_item.number}")

            target_series_id = payload.series_id or (int(final_series["id"]) if final_series else None)
            if dl.archive_bytes or dl.archive_url:
                raw_bytes = dl.archive_bytes
                if raw_bytes is None and dl.archive_url:
                    r = await client.get(dl.archive_url, headers=dl.archive_headers)
                    r.raise_for_status()
                    raw_bytes = r.content
                suffix = Path(dl.archive_filename).suffix.lower() or ".cbz"
                tmp_arch: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        dir=settings.tmp_dir,
                        prefix=f"plugin_{conn.manifest.id}_",
                        suffix=suffix,
                        delete=False,
                    ) as tf:
                        tmp_arch = Path(tf.name)
                        tf.write(raw_bytes or b"")
                    ser, chap = import_archive_file(
                        settings,
                        db,
                        tmp_arch,
                        series_id=target_series_id,
                        series_title=payload.work_title,
                        chapter_number=ch_item.number,
                        chapter_title=ch_item.title,
                        volume=ch_item.volume,
                        source_name=source_label,
                        language=payload.language,
                    )
                finally:
                    if tmp_arch is not None:
                        tmp_arch.unlink(missing_ok=True)
            elif dl.pages:
                images_payload: list[tuple[str, bytes]] = []
                for page in dl.pages:
                    if cancel_cb and cancel_cb():
                        raise ImportCancelledError("Importação cancelada pelo usuário.")
                    if page.data is not None:
                        images_payload.append((page.filename, page.data))
                    elif page.local_path is not None and page.local_path.exists():
                        images_payload.append((page.filename, page.local_path.read_bytes()))
                    elif page.url:
                        r = await client.get(page.url, headers=page.headers)
                        r.raise_for_status()
                        images_payload.append((page.filename, r.content))
                ser, chap = import_image_bytes_as_chapter(
                    settings,
                    db,
                    images=images_payload,
                    series_id=target_series_id,
                    series_title=payload.work_title,
                    chapter_number=ch_item.number,
                    chapter_title=ch_item.title,
                    volume=ch_item.volume,
                    source_name=source_label,
                    author=payload.author,
                    description=payload.description,
                    language=payload.language,
                )
            else:
                raise ValueError(f"Conector não retornou páginas nem arquivo para o capítulo {ch_item.number}.")

            final_series = ser
            imported_chapters.append(chap)

        if final_series:
            updates: dict[str, Any] = {}
            if payload.author and not final_series.get("author"):
                updates["author"] = payload.author
            if payload.description and not final_series.get("description"):
                updates["description"] = payload.description
            if payload.cover_url and not final_series.get("has_cover"):
                try:
                    r = await client.get(payload.cover_url)
                    if r.status_code == 200:
                        tmp_c: Path | None = None
                        try:
                            with tempfile.NamedTemporaryFile(
                                dir=settings.tmp_dir,
                                prefix=f"plugin_cover_{final_series['id']}_",
                                suffix=".img",
                                delete=False,
                            ) as tf:
                                tmp_c = Path(tf.name)
                                tf.write(r.content)
                            dest = settings.covers_dir / f"series_{final_series['id']}.jpg"
                            make_cover_thumbnail(tmp_c, dest)
                            updates["cover_path"] = str(dest)
                        finally:
                            if tmp_c is not None:
                                tmp_c.unlink(missing_ok=True)
                except Exception:
                    pass
            if updates:
                final_series = db.update_series(int(final_series["id"]), **updates) or final_series

    return {"series": final_series, "chapters": imported_chapters}
