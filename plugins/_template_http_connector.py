"""
Template oficial do SDK de Conectores HTTP do KomaHub.

Este arquivo começa com `_` para não ser carregado automaticamente.
Para criar um novo conector para qualquer API ou catálogo que você tenha autorização de acessar:
  1. Copie este arquivo para `plugins/meu_conector.py` (sem `_` no início).
  2. Preencha `manifest` e os 3 métodos assíncronos (`search`, `list_chapters`, `fetch_chapter`).
  3. Na interface Web do KomaHub, vá em "Plugins & Monitor" e clique em "Recarregar Plugins".
"""

from __future__ import annotations

import httpx

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    ConnectorPage,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem


class TemplateHttpConnector(BaseConnector):
    manifest = PluginManifest(
        id="template_http_connector",
        name="Meu Conector HTTP Customizado",
        version="1.0.0",
        description="Template de exemplo para conectar qualquer API JSON/REST ou servidor próprio ao KomaHub.",
        author="Seu Nome",
        languages=["pt-BR", "en"],
        builtin=False,
        supports_search=True,
    )

    API_BASE = "https://api.exemplo.local"
    DEFAULT_HEADERS = {
        "User-Agent": "KomaHub-Plugin/1.0",
        "Accept": "application/json",
    }

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        """Passo 1: Buscar obras na API externa e devolver uma lista de ConnectorSearchItem."""
        async with httpx.AsyncClient(timeout=20.0, headers=self.DEFAULT_HEADERS) as client:
            resp = await client.get(f"{self.API_BASE}/works", params={"q": query, "page": page})
            resp.raise_for_status()
            items = resp.json().get("items", [])

        return [
            ConnectorSearchItem(
                work_id=str(item["id"]),
                title=str(item["title"]),
                author=str(item.get("author", "")),
                description=str(item.get("description", "")),
                cover_url=item.get("cover_url"),
                language=str(item.get("language", "pt-BR")),
            )
            for item in items
        ]

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        """Passo 2: Listar capítulos/volumes disponíveis para o work_id escolhido."""
        async with httpx.AsyncClient(timeout=20.0, headers=self.DEFAULT_HEADERS) as client:
            resp = await client.get(f"{self.API_BASE}/works/{work_id}/chapters")
            resp.raise_for_status()
            chapters = resp.json().get("chapters", [])

        return [
            ConnectorChapterItem(
                chapter_id=str(ch["id"]),
                number=str(ch["number"]),
                title=str(ch.get("title", "")),
                volume=ch.get("volume"),
                language=str(ch.get("language", "pt-BR")),
                format_hint=f"{ch.get('pages', '?')} págs",
            )
            for ch in chapters
        ]

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        """
        Passo 3: Devolver as páginas OU um arquivo completo (.cbz/.zip/.epub/.pdf).

        O KomaHub baixa automaticamente os URLs (respeitando `headers`), importa na Biblioteca
        e disponibiliza para conversão E-Ink, montagem de volumes e OPDS!
        """
        async with httpx.AsyncClient(timeout=20.0, headers=self.DEFAULT_HEADERS) as client:
            resp = await client.get(f"{self.API_BASE}/chapters/{chapter_id}/pages")
            resp.raise_for_status()
            data = resp.json()

        # Opção A: A API entrega um arquivo pronto (.cbz / .epub / .pdf)
        if data.get("archive_url"):
            return ConnectorDownloadResult(
                archive_url=data["archive_url"],
                archive_filename=data.get("filename", f"ch_{chapter_id}.cbz"),
                archive_headers=self.DEFAULT_HEADERS,
            )

        # Opção B: A API entrega uma lista ordenada de URLs de imagens (PNG/JPG/WebP)
        pages = [
            ConnectorPage(
                filename=f"{idx:04d}.png",
                url=url,
                headers=self.DEFAULT_HEADERS,
            )
            for idx, url in enumerate(data.get("page_urls", []), start=1)
        ]
        return ConnectorDownloadResult(pages=pages)
