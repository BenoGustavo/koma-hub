"""
Plugin Kavita Local para o KomaHub.

Conecta à sua instância pessoal do Kavita usando a OPDS / Auth Key oficial
(gerada em Kavita -> User Settings -> Auth Keys / OPDS).
Configure direto na interface Web (Plugins & Monitor -> Kavita Local -> Configurar).
"""

from __future__ import annotations

import os
from urllib.parse import quote

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    PluginConfigField,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem
from komahub.services.importer import infer_chapter_number
from komahub.services.opds_client import browse_opds_url


class KavitaLocalPlugin(BaseConnector):
    manifest = PluginManifest(
        id="kavita_local",
        name="Kavita (Servidor Pessoal)",
        version="1.0.0",
        description="Conecta à sua instância pessoal do Kavita usando a Auth/OPDS Key oficial (User Settings -> Auth Keys).",
        author="KomaHub SDK",
        languages=["multi"],
        builtin=False,
        supports_search=True,
        homepage="https://www.kavitareader.com",
        config_schema=[
            PluginConfigField(
                key="url",
                label="URL do Servidor Kavita",
                type="text",
                default="http://127.0.0.1:5000",
                required=True,
                placeholder="http://192.168.1.10:5000",
            ),
            PluginConfigField(
                key="api_key",
                label="Kavita OPDS / Auth Key",
                type="password",
                default="",
                required=True,
                placeholder="Copie em Kavita -> User Settings -> Auth Keys",
            ),
        ],
    )

    def _base_and_key(self) -> tuple[str, str]:
        base = str(self.get_config("url") or os.environ.get("KAVITA_URL", "http://127.0.0.1:5000")).rstrip("/")
        key = str(self.get_config("api_key") or os.environ.get("KAVITA_API_KEY", "")).strip()
        if not key:
            raise RuntimeError("Configure a OPDS/Auth Key do Kavita clicando em 'Configurar' neste plugin.")
        return base, key

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        base, key = self._base_and_key()
        q = query.strip()
        url = (
            f"{base}/api/opds/{quote(key)}/search?query={quote(q)}"
            if q
            else f"{base}/api/opds/{quote(key)}/all-series?pageNumber={max(1, page)}"
        )
        try:
            feed = await browse_opds_url(url)
        except Exception:
            # Fallback to OPDS root catalog if endpoint differs across Kavita versions
            feed = await browse_opds_url(f"{base}/api/opds/{quote(key)}")

        results: list[ConnectorSearchItem] = []
        for entry in feed.entries:
            if entry.navigation_links:
                href = entry.navigation_links[0].href
                results.append(
                    ConnectorSearchItem(
                        work_id=f"nav|{href}",
                        title=entry.title,
                        author=entry.author or "Kavita",
                        description=entry.summary[:400],
                        cover_url=entry.cover_url,
                    )
                )
            elif entry.acquisition_links:
                href = entry.acquisition_links[0].href
                results.append(
                    ConnectorSearchItem(
                        work_id=f"acq|{href}",
                        title=entry.title,
                        author=entry.author or "Kavita",
                        description=entry.summary[:400],
                        cover_url=entry.cover_url,
                    )
                )
        return results

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        if "|" not in work_id:
            return []
        kind, href = work_id.split("|", 1)
        if kind == "acq":
            return [
                ConnectorChapterItem(
                    chapter_id=href,
                    number="1",
                    title=href.rsplit("/", 1)[-1] or "Volume Kavita",
                    format_hint="Kavita",
                )
            ]

        feed = await browse_opds_url(href)
        chapters: list[ConnectorChapterItem] = []
        seq = 1
        for entry in feed.entries:
            if entry.acquisition_links:
                lk = entry.acquisition_links[0]
                fmt = (lk.type or "CBZ").split("/")[-1].replace("vnd.comicbook+zip", "CBZ").replace("epub+zip", "EPUB").upper()
                chapters.append(
                    ConnectorChapterItem(
                        chapter_id=lk.href,
                        number=infer_chapter_number(entry.title, fallback=str(seq)),
                        title=entry.title,
                        format_hint=fmt,
                    )
                )
                seq += 1
            elif entry.navigation_links:
                # Recurse one level if series groups into volume sub-feeds
                try:
                    sub = await browse_opds_url(entry.navigation_links[0].href)
                    for sub_e in sub.entries:
                        if not sub_e.acquisition_links:
                            continue
                        lk = sub_e.acquisition_links[0]
                        fmt = (lk.type or "CBZ").split("/")[-1].replace("vnd.comicbook+zip", "CBZ").replace("epub+zip", "EPUB").upper()
                        chapters.append(
                            ConnectorChapterItem(
                                chapter_id=lk.href,
                                number=infer_chapter_number(sub_e.title, fallback=str(seq)),
                                title=sub_e.title,
                                format_hint=fmt,
                            )
                        )
                        seq += 1
                except Exception:
                    continue
        return chapters

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        fname = chapter_id.split("?")[0].rsplit("/", 1)[-1] or "kavita_item.cbz"
        if "." not in fname:
            fname += ".cbz"
        return ConnectorDownloadResult(
            archive_url=chapter_id,
            archive_filename=fname,
        )
