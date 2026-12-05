from __future__ import annotations

from typing import Any

from komahub.connectors.registry import ConnectorRegistry
from komahub.db import Database
from komahub.services.health import _canonical_chapter_num
from komahub.services.importer import infer_chapter_number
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
