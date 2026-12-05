from __future__ import annotations

import httpx

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem

IA_SEARCH_URL = "https://archive.org/advancedsearch.php"
IA_META_URL = "https://archive.org/metadata/{identifier}"
IA_DOWNLOAD_URL = "https://archive.org/download/{identifier}/{filename}"
IA_THUMB_URL = "https://archive.org/services/img/{identifier}"


class InternetArchiveComicsConnector(BaseConnector):
    """
    Built-in open/public-domain connector backed by the Internet Archive public API.
    Supports CBZ, EPUB, ZIP, and PDF open-access comics, fanzines, and manga collections.
    """

    manifest = PluginManifest(
        id="internet_archive_comics",
        name="Internet Archive (Quadrinhos & Mangás Abertos)",
        version="1.2.0",
        description="Busca e importa quadrinhos, fanzines e mangás de acervos abertos/domínio público do Internet Archive em CBZ, EPUB, ZIP e PDF.",
        author="KomaHub Built-in",
        languages=["multi", "en", "pt", "ja"],
        builtin=True,
        supports_search=True,
        homepage="https://archive.org/details/comics",
    )

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        cleaned = query.strip()
        fmt_filter = '(format:"Comic Book ZIP" OR format:"EPUB" OR format:"Text PDF" OR format:"Additional Text PDF" OR format:"ZIP")'
        if cleaned:
            q_expr = (
                f'({cleaned}) AND mediatype:texts AND '
                f'(collection:comics OR subject:comics OR subject:manga OR subject:"graphic novels") AND {fmt_filter}'
            )
        else:
            q_expr = f'mediatype:texts AND (collection:comics OR subject:manga) AND {fmt_filter}'

        params = {
            "q": q_expr,
            "fl[]": ["identifier", "title", "creator", "description", "language"],
            "rows": 20,
            "page": max(1, page),
            "output": "json",
            "sort[]": "downloads desc",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(IA_SEARCH_URL, params=params)
            resp.raise_for_status()
            docs = resp.json().get("response", {}).get("docs", [])

        results: list[ConnectorSearchItem] = []
        for doc in docs:
            ident = doc.get("identifier")
            if not ident:
                continue
            creator = doc.get("creator", "")
            if isinstance(creator, list):
                creator = ", ".join(str(c) for c in creator)
            desc = doc.get("description", "")
            if isinstance(desc, list):
                desc = " ".join(str(d) for d in desc)
            lang = doc.get("language", "multi")
            if isinstance(lang, list):
                lang = str(lang[0]) if lang else "multi"
            results.append(
                ConnectorSearchItem(
                    work_id=str(ident),
                    title=str(doc.get("title") or ident),
                    author=str(creator),
                    description=str(desc)[:500],
                    cover_url=IA_THUMB_URL.format(identifier=ident),
                    language=str(lang),
                )
            )
        return results

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(IA_META_URL.format(identifier=work_id))
            resp.raise_for_status()
            payload = resp.json()

        files = payload.get("files") or []
        chapters: list[ConnectorChapterItem] = []
        idx = 1
        # Prefer CBZ/EPUB/ZIP first, then PDF
        priority = {".cbz": 0, ".epub": 1, ".zip": 2, ".pdf": 3}
        candidates = []
        for f in files:
            name = str(f.get("name") or "")
            lower = name.lower()
            ext = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
            if ext not in priority:
                continue
            if lower.endswith(("_jp2.zip", "_scandata.zip", "_text.pdf", "_bw.pdf")):
                continue
            candidates.append((priority[ext], name, f))

        candidates.sort(key=lambda t: (t[0], t[1].lower()))
        for _, name, f in candidates:
            size_str = f.get("size")
            hint = name.rsplit(".", 1)[-1].upper()
            if size_str and str(size_str).isdigit():
                hint += f" ({int(size_str) // 1024} KB)"
            chapters.append(
                ConnectorChapterItem(
                    chapter_id=name,
                    number=str(idx),
                    title=name,
                    format_hint=hint,
                )
            )
            idx += 1
        return chapters

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        url = IA_DOWNLOAD_URL.format(identifier=work_id, filename=chapter_id)
        return ConnectorDownloadResult(
            archive_url=url,
            archive_filename=chapter_id,
        )
