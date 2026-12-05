"""
Plugin Komga Local (API REST oficial) para o KomaHub.

Configure direto pela interface Web (botão "Configurar" no card do plugin) ou via variáveis de ambiente.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

import httpx

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    PluginConfigField,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem


class KomgaLocalPlugin(BaseConnector):
    manifest = PluginManifest(
        id="komga_local",
        name="Komga (Servidor Pessoal REST)",
        version="1.1.0",
        description="Conecta em um servidor Komga pessoal via API REST. Configure URL e API Key direto na interface Web.",
        author="KomaHub SDK",
        languages=["multi"],
        builtin=False,
        supports_search=True,
        homepage="https://komga.org",
        config_schema=[
            PluginConfigField(
                key="url",
                label="URL do Servidor Komga",
                type="text",
                default="http://127.0.0.1:25600",
                required=True,
                placeholder="http://192.168.1.10:25600",
            ),
            PluginConfigField(
                key="api_key",
                label="API Key (Komga >= 1.14)",
                type="password",
                default="",
                placeholder="Opcional se usar usuário/senha",
            ),
            PluginConfigField(
                key="username",
                label="Usuário / E-mail (alternativo)",
                type="text",
                default="",
            ),
            PluginConfigField(
                key="password",
                label="Senha (alternativo)",
                type="password",
                default="",
            ),
        ],
    )

    def _base_url(self) -> str:
        val = self.get_config("url") or os.environ.get("KOMGA_URL", "http://127.0.0.1:25600")
        return str(val).rstrip("/")

    def _headers(self) -> dict[str, str]:
        api_key = str(self.get_config("api_key") or os.environ.get("KOMGA_API_KEY", "")).strip()
        if api_key:
            return {"X-API-Key": api_key, "Accept": "application/json"}
        user = str(self.get_config("username") or os.environ.get("KOMGA_USER", "")).strip()
        pwd = str(self.get_config("password") or os.environ.get("KOMGA_PASS", ""))
        if user:
            token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
            return {"Authorization": f"Basic {token}", "Accept": "application/json"}
        return {"Accept": "application/json"}

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        base = self._base_url()
        params = {"page": max(0, page - 1), "size": 24}
        if query.strip():
            params["search"] = query.strip()

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{base}/api/v1/series", params=params, headers=self._headers())
            resp.raise_for_status()
            items = resp.json().get("content") or []

        results: list[ConnectorSearchItem] = []
        for s in items:
            sid = str(s.get("id") or "")
            meta = s.get("metadata") or {}
            results.append(
                ConnectorSearchItem(
                    work_id=sid,
                    title=str(meta.get("title") or s.get("name") or sid),
                    author=str(meta.get("publisher") or ""),
                    description=str(meta.get("summary") or "")[:400],
                    cover_url=f"{base}/api/v1/series/{sid}/thumbnail",
                    language=str(meta.get("language") or "multi"),
                )
            )
        return results

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        base = self._base_url()
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(
                f"{base}/api/v1/series/{work_id}/books",
                params={"unpaged": "true", "sort": "metadata.numberSort,asc"},
                headers=self._headers(),
            )
            resp.raise_for_status()
            books = resp.json().get("content") or []

        chapters: list[ConnectorChapterItem] = []
        for idx, b in enumerate(books, start=1):
            bid = str(b.get("id") or "")
            meta = b.get("metadata") or {}
            media = b.get("media") or {}
            fname = Path(str(b.get("url") or f"{bid}.cbz")).name
            chapters.append(
                ConnectorChapterItem(
                    chapter_id=f"{bid}|{fname}",
                    number=str(meta.get("number") or idx),
                    title=str(meta.get("title") or b.get("name") or fname),
                    format_hint=f"{media.get('pagesCount', '?')} págs",
                )
            )
        return chapters

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        base = self._base_url()
        book_id, fname = chapter_id.split("|", 1) if "|" in chapter_id else (chapter_id, f"{chapter_id}.cbz")
        return ConnectorDownloadResult(
            archive_url=f"{base}/api/v1/books/{book_id}/file",
            archive_filename=fname,
            archive_headers=self._headers(),
        )
