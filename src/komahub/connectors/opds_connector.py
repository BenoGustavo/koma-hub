from __future__ import annotations

import base64
from urllib.parse import quote

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem
from komahub.services.importer import infer_chapter_number
from komahub.services.opds_client import browse_opds_url


class UnifiedOpdsConnector(BaseConnector):
    """
    Built-in connector that exposes all OPDS 1.2 / 2.0 catalogs saved by the user
    inside the unified Plugins & Update Monitor workflow.
    """

    manifest = PluginManifest(
        id="saved_opds_catalogs",
        name="Catálogos OPDS Salvos (Busca Unificada)",
        version="1.0.0",
        description="Pesquisa, importa e monitora obras diretamente de todos os servidores OPDS (Komga, Kavita, Calibre, bibliotecas públicas) salvos na aba Catálogos OPDS.",
        author="KomaHub Built-in",
        languages=["multi"],
        builtin=True,
        supports_search=True,
    )

    def _auth_headers(self, username: str, password: str) -> dict[str, str]:
        if not username:
            return {}
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        db = self.context.get("db")
        if db is None:
            return []

        feeds = db.list_opds_feeds()
        q = query.strip().lower()
        results: list[ConnectorSearchItem] = []

        for feed in feeds:
            feed_id = int(feed["id"])
            username = feed.get("username") or ""
            password = feed.get("password") or ""
            try:
                root = await browse_opds_url(feed["url"], username=username, password=password)
            except Exception:
                continue

            # If feed exposes OpenSearch template with {searchTerms} and user typed a query, use it
            target_browse = root
            if q and root.search_url and "{searchTerms}" in root.search_url:
                try:
                    target_browse = await browse_opds_url(
                        root.search_url.replace("{searchTerms}", quote(query.strip())),
                        username=username,
                        password=password,
                    )
                except Exception:
                    target_browse = root

            for entry in target_browse.entries:
                if q and q not in entry.title.lower() and q not in (entry.summary or "").lower() and q not in (entry.author or "").lower():
                    continue
                if entry.navigation_links:
                    work_href = entry.navigation_links[0].href
                    results.append(
                        ConnectorSearchItem(
                            work_id=f"{feed_id}|nav|{work_href}",
                            title=entry.title,
                            author=entry.author or feed["name"],
                            description=entry.summary or f"Seção OPDS em {feed['name']}",
                            cover_url=entry.cover_url,
                        )
                    )
                elif entry.acquisition_links:
                    acq = entry.acquisition_links[0].href
                    results.append(
                        ConnectorSearchItem(
                            work_id=f"{feed_id}|acq|{acq}",
                            title=entry.title,
                            author=entry.author or feed["name"],
                            description=entry.summary or f"Arquivo OPDS em {feed['name']}",
                            cover_url=entry.cover_url,
                        )
                    )
        return results

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        db = self.context.get("db")
        if db is None or "|" not in work_id:
            return []

        parts = work_id.split("|", 2)
        if len(parts) != 3:
            return []
        feed_id_str, kind, href = parts
        feed = db.get_opds_feed(int(feed_id_str)) if feed_id_str.isdigit() else None
        username = (feed or {}).get("username") or ""
        password = (feed or {}).get("password") or ""

        if kind == "acq":
            return [
                ConnectorChapterItem(
                    chapter_id=f"{feed_id_str}|{href}",
                    number="1",
                    title=href.rsplit("/", 1)[-1] or "Arquivo OPDS",
                    format_hint="OPDS",
                )
            ]

        browse = await browse_opds_url(href, username=username, password=password)
        chapters: list[ConnectorChapterItem] = []
        seq = 1
        for entry in browse.entries:
            if not entry.acquisition_links:
                continue
            link = entry.acquisition_links[0]
            num = infer_chapter_number(entry.title, fallback=str(seq))
            fmt = (link.type or "CBZ").split("/")[-1].replace("vnd.comicbook+zip", "CBZ").replace("epub+zip", "EPUB").upper()
            chapters.append(
                ConnectorChapterItem(
                    chapter_id=f"{feed_id_str}|{link.href}",
                    number=num,
                    title=entry.title,
                    format_hint=fmt,
                )
            )
            seq += 1
        return chapters

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        db = self.context.get("db")
        feed_id_str, dl_url = chapter_id.split("|", 1)
        feed = db.get_opds_feed(int(feed_id_str)) if (db and feed_id_str.isdigit()) else None
        headers = self._auth_headers((feed or {}).get("username") or "", (feed or {}).get("password") or "")
        fname = dl_url.split("?")[0].rsplit("/", 1)[-1] or "chapter.cbz"
        if "." not in fname:
            fname += ".cbz"
        return ConnectorDownloadResult(
            archive_url=dl_url,
            archive_filename=fname,
            archive_headers=headers,
        )
