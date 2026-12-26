from __future__ import annotations

import asyncio
import html
import re
import tempfile
from pathlib import Path
from typing import Any

import httpx

from komahub.config import Settings
from komahub.db import Database
from komahub.models import MetadataApplyRequest, MetadataCandidate
from komahub.services.imaging import make_cover_thumbnail

ANILIST_URL = "https://graphql.anilist.co"
MANGADEX_API_URL = "https://api.mangadex.org"
MANGADEX_UPLOADS_URL = "https://uploads.mangadex.org"
_HTTP_HEADERS = {"User-Agent": "KomaHub/1.3 (+https://github.com/BenoGustavo/koma-hub)"}

_SEARCH_QUERY = """
query ($search: String, $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    media(search: $search, type: MANGA, sort: SEARCH_MATCH) {
      id
      title {
        romaji
        english
        native
      }
      description(asHtml: false)
      genres
      volumes
      chapters
      status
      coverImage {
        extraLarge
        large
      }
      staff(perPage: 6) {
        edges {
          role
          node {
            name {
              full
            }
          }
        }
      }
    }
  }
}
"""

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_description(raw: str | None) -> str:
    if not raw:
        return ""
    text = _HTML_TAG_RE.sub("", raw)
    return html.unescape(text).strip()


async def search_anilist_manga(query: str, limit: int = 8) -> list[MetadataCandidate]:
    """Search public manga metadata via AniList GraphQL API (no key required)."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            ANILIST_URL,
            json={"query": _SEARCH_QUERY, "variables": {"search": query, "perPage": limit}},
            headers={"Accept": "application/json"},
        )
        resp.raise_for_status()
        payload = resp.json()

    media_list = payload.get("data", {}).get("Page", {}).get("media", [])
    results: list[MetadataCandidate] = []
    for item in media_list:
        title_obj = item.get("title") or {}
        primary_title = title_obj.get("english") or title_obj.get("romaji") or title_obj.get("native") or "Sem título"
        author = ""
        artist = ""
        for edge in (item.get("staff") or {}).get("edges") or []:
            role = (edge.get("role") or "").lower()
            full_name = ((edge.get("node") or {}).get("name") or {}).get("full") or ""
            if not full_name:
                continue
            if "story" in role and not author:
                author = full_name
            if "art" in role and not artist:
                artist = full_name
        if not author and artist:
            author = artist
        cover_obj = item.get("coverImage") or {}
        results.append(
            MetadataCandidate(
                anilist_id=int(item["id"]),
                title=primary_title,
                native_title=title_obj.get("native") or "",
                english_title=title_obj.get("english") or "",
                author=author,
                artist=artist,
                description=_clean_description(item.get("description")),
                genres=list(item.get("genres") or []),
                volumes=item.get("volumes"),
                chapters=item.get("chapters"),
                cover_url=cover_obj.get("extraLarge") or cover_obj.get("large"),
                status=item.get("status") or "",
            )
        )
    return results


async def apply_metadata_to_series(
    settings: Settings,
    db: Database,
    series_id: int,
    req: MetadataApplyRequest,
) -> dict:
    series = db.get_series(series_id)
    if not series:
        raise ValueError(f"Série {series_id} não encontrada.")

    cover_path: str | None = None
    if req.cover_url:
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                r = await client.get(req.cover_url)
                r.raise_for_status()
                tmp_cover: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        dir=settings.tmp_dir,
                        prefix=f"cover_dl_{series_id}_",
                        suffix=".img",
                        delete=False,
                    ) as tf:
                        tmp_cover = Path(tf.name)
                        tf.write(r.content)
                    dest = settings.covers_dir / f"series_{series_id}.jpg"
                    make_cover_thumbnail(tmp_cover, dest)
                    cover_path = str(dest)
                finally:
                    if tmp_cover is not None:
                        tmp_cover.unlink(missing_ok=True)
        except Exception:
            cover_path = None

    computed_cpv: int | None = None
    if req.volumes and req.chapters and req.volumes > 0 and req.chapters >= req.volumes:
        computed_cpv = max(1, min(30, round(req.chapters / req.volumes)))

    updated = db.update_series(
        series_id,
        title=req.title if req.title else None,
        author=req.author or None,
        artist=req.artist or None,
        description=req.description or None,
        tags=req.genres if req.genres else None,
        anilist_id=req.anilist_id,
        cover_path=cover_path,
        expected_volumes=req.volumes,
        expected_chapters=req.chapters,
        chapters_per_volume=computed_cpv,
    )
    return updated or series


# ---- Batch Per-Volume Official Cover Fetcher (MangaDex Public API) ----

_TITLE_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_SAFE_VOL_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SPINOFF_TOKENS = ("oneshot", "one-shot", "anthology", "doujinshi", "colored", "fan colored", "novel")


def _norm_title(text: str) -> str:
    return _TITLE_CLEAN_RE.sub(" ", (text or "").lower()).strip()


def _norm_volume_key(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    try:
        val = float(s)
        if val.is_integer():
            return str(int(val))
        return f"{val:g}"
    except ValueError:
        return s.lower()


def _extract_mangadex_titles(item: dict[str, Any]) -> list[str]:
    attrs = item.get("attributes") or {}
    titles: list[str] = []
    title_map = attrs.get("title") or {}
    if isinstance(title_map, dict):
        titles.extend(str(v) for v in title_map.values() if v)
    for alt in attrs.get("altTitles") or []:
        if isinstance(alt, dict):
            titles.extend(str(v) for v in alt.values() if v)
    return titles


def _pick_best_mangadex_manga(
    candidates: list[dict[str, Any]],
    query: str,
    anilist_id: int | None = None,
) -> tuple[dict[str, Any], str] | None:
    if not candidates:
        return None
    q_norm = _norm_title(query)
    q_has_spinoff = any(tok in q_norm for tok in _SPINOFF_TOKENS)
    best_item: dict[str, Any] | None = None
    best_title = ""
    best_score = -10_000

    for item in candidates:
        attrs = item.get("attributes") or {}
        links = attrs.get("links") or {}
        titles = _extract_mangadex_titles(item)
        primary = next(iter((attrs.get("title") or {}).values()), "") or (titles[0] if titles else "")
        score = 0

        if anilist_id and str(links.get("al") or "").strip() == str(anilist_id):
            score += 1000

        normed = [_norm_title(t) for t in titles if t]
        if q_norm and q_norm in normed:
            score += 500
        elif q_norm and any(t.startswith(q_norm) for t in normed):
            score += 220
        elif q_norm and any(q_norm in t for t in normed):
            score += 120

        primary_norm = _norm_title(primary)
        if not q_has_spinoff and any(tok in primary_norm for tok in _SPINOFF_TOKENS):
            score -= 180
        if attrs.get("publicationDemographic"):
            score += 20
        if attrs.get("lastVolume"):
            score += 15

        if score > best_score:
            best_score = score
            best_item = item
            best_title = primary

    if best_item is None:
        return None
    return best_item, best_title


async def fetch_and_apply_volume_covers(
    settings: Settings,
    db: Database,
    series_id: int,
    *,
    overwrite_existing: bool = False,
    query_override: str | None = None,
    preferred_locales: tuple[str, ...] = ("pt-br", "en", "ja"),
) -> dict[str, Any]:
    """
    Search MangaDex for a series' official tankōbon volume covers and apply them
    in batch to all volumes of `series_id`.
    """
    series = db.get_series(series_id)
    if not series:
        raise ValueError(f"Série {series_id} não encontrada.")

    vol_data = db.get_series_volumes(series_id)
    volumes = (vol_data or {}).get("volumes") or []
    if not volumes:
        raise ValueError("Nenhum volume organizado ainda. Clique em 'Organizar Volumes' primeiro.")

    search_query = (query_override or "").strip() or str(series["title"]).strip()
    anilist_id = series.get("anilist_id")

    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True, headers=_HTTP_HEADERS) as client:
        search_resp = await client.get(
            f"{MANGADEX_API_URL}/manga",
            params=[
                ("title", search_query),
                ("limit", "10"),
                ("order[relevance]", "desc"),
                ("contentRating[]", "safe"),
                ("contentRating[]", "suggestive"),
                ("contentRating[]", "erotica"),
            ],
        )
        search_resp.raise_for_status()
        candidates = (search_resp.json() or {}).get("data") or []
        picked = _pick_best_mangadex_manga(candidates, search_query, anilist_id=anilist_id)
        if not picked:
            raise ValueError(f"Obra '{search_query}' não encontrada no catálogo de capas (MangaDex).")

        manga_obj, matched_title = picked
        manga_id = str(manga_obj["id"])

        # Paginate all cover art entries for the matched manga
        all_covers: list[dict[str, Any]] = []
        offset = 0
        while True:
            cov_resp = await client.get(
                f"{MANGADEX_API_URL}/cover",
                params=[
                    ("manga[]", manga_id),
                    ("limit", "100"),
                    ("offset", str(offset)),
                    ("order[volume]", "asc"),
                ],
            )
            cov_resp.raise_for_status()
            payload = cov_resp.json() or {}
            batch = payload.get("data") or []
            all_covers.extend(batch)
            total = int(payload.get("total") or len(all_covers))
            offset += len(batch)
            if not batch or offset >= total or offset >= 500:
                break

        # Choose the highest-priority locale cover per normalized volume number
        locale_rank = {loc.lower(): idx for idx, loc in enumerate(preferred_locales)}
        best_cover_by_vol: dict[str, tuple[int, str]] = {}
        for cov in all_covers:
            attrs = cov.get("attributes") or {}
            vol_key = _norm_volume_key(attrs.get("volume"))
            fname = str(attrs.get("fileName") or "").strip()
            if not vol_key or not fname:
                continue
            loc = str(attrs.get("locale") or "").lower()
            rank = locale_rank.get(loc, len(preferred_locales) + 1)
            prev = best_cover_by_vol.get(vol_key)
            if prev is None or rank < prev[0]:
                best_cover_by_vol[vol_key] = (rank, fname)

        sem = asyncio.Semaphore(4)
        updated_vols: list[str] = []
        skipped_vols: list[str] = []
        not_found_vols: list[str] = []
        failed_vols: list[str] = []

        async def _download_one(vol_entry: dict[str, Any]) -> None:
            v_label = str(vol_entry["volume"])
            if vol_entry.get("has_custom_cover") and not overwrite_existing:
                skipped_vols.append(v_label)
                return
            vol_key = _norm_volume_key(v_label)
            matched = best_cover_by_vol.get(vol_key)
            if not matched:
                not_found_vols.append(v_label)
                return
            _, file_name = matched
            img_url = f"{MANGADEX_UPLOADS_URL}/covers/{manga_id}/{file_name}"
            slug = _SAFE_VOL_SLUG_RE.sub("_", v_label.strip()) or "vol"
            dest = settings.covers_dir / f"series_{series_id}_vol_{slug}.jpg"
            async with sem:
                tmp_path: Path | None = None
                try:
                    r = await client.get(img_url)
                    r.raise_for_status()
                    with tempfile.NamedTemporaryFile(
                        dir=settings.tmp_dir,
                        prefix=f"vol_auto_{series_id}_{slug}_",
                        suffix=".img",
                        delete=False,
                    ) as tf:
                        tmp_path = Path(tf.name)
                        tf.write(r.content)
                    await asyncio.to_thread(make_cover_thumbnail, tmp_path, dest, (900, 1350))
                    db.set_volume_cover(series_id, v_label, str(dest))
                    updated_vols.append(v_label)
                except Exception:
                    failed_vols.append(v_label)
                finally:
                    if tmp_path is not None:
                        tmp_path.unlink(missing_ok=True)

        await asyncio.gather(*(_download_one(v) for v in volumes))

    refreshed = db.get_series_volumes(series_id)
    return {
        "series_id": series_id,
        "matched_title": matched_title,
        "mangadex_id": manga_id,
        "source": "mangadex",
        "total_volumes": len(volumes),
        "updated_count": len(updated_vols),
        "skipped_count": len(skipped_vols),
        "not_found_volumes": not_found_vols,
        "failed_volumes": failed_vols,
        "volumes_data": refreshed,
    }
