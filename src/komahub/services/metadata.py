from __future__ import annotations

import html
import re
import tempfile
from pathlib import Path

import httpx

from komahub.config import Settings
from komahub.db import Database
from komahub.models import MetadataApplyRequest, MetadataCandidate
from komahub.services.imaging import make_cover_thumbnail

ANILIST_URL = "https://graphql.anilist.co"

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
