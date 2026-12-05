"""
Plugin Suwayomi-Server Local (API GraphQL oficial) para o KomaHub.

Conecta à sua instância pessoal do Suwayomi-Server rodando localmente ou na rede local
(ex.: http://127.0.0.1:4567) para importar obras da sua biblioteca local para o Estúdio E-Ink
e servidor OPDS do KomaHub.

Configure direto na interface Web (Plugins & Monitor -> Suwayomi Local -> Configurar).
"""

from __future__ import annotations

import base64
import os
from typing import Any
from urllib.parse import urljoin

import httpx

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    ConnectorPage,
    PluginConfigField,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem

_LIBRARY_QUERY_V1 = """
query GetLibraryMangas {
  mangas(condition: { inLibrary: true }) {
    nodes {
      id
      title
      author
      description
      thumbnailUrl
    }
  }
}
"""

_LIBRARY_QUERY_V2 = """
query GetLibraryMangasV2 {
  mangas(filter: { user: { inLibrary: { equalTo: true } } }) {
    nodes {
      id
      title
      author
      description
      thumbnailUrl
    }
  }
}
"""

_CHAPTERS_QUERY = """
query GetMangaChapters($mangaId: Int!) {
  manga(id: $mangaId) {
    id
    title
    chapters {
      nodes {
        id
        name
        chapterNumber
        pageCount
        isDownloaded
        sourceOrder
      }
    }
  }
}
"""

_CHAPTERS_QUERY_TOP = """
query GetChaptersByManga($mangaId: Int!) {
  chapters(condition: { mangaId: $mangaId }) {
    nodes {
      id
      name
      chapterNumber
      pageCount
      isDownloaded
      sourceOrder
    }
  }
}
"""

_FETCH_PAGES_MUTATION = """
mutation FetchChapterPages($chapterId: Int!) {
  fetchChapterPages(input: { chapterId: $chapterId }) {
    pages
  }
}
"""

_FETCH_PAGES_MUTATION_ALT = """
mutation FetchChapterPagesAlt($chapterId: Int!) {
  fetchChapterPages(input: { id: $chapterId }) {
    pages
  }
}
"""


class SuwayomiLocalPlugin(BaseConnector):
    manifest = PluginManifest(
        id="suwayomi_local",
        name="Suwayomi-Server (Biblioteca Local)",
        version="1.1.0",
        description="Importa obras já salvas na sua biblioteca local do Suwayomi-Server para o KomaHub.",
        author="KomaHub",
        languages=["multi"],
        builtin=False,
        supports_search=True,
        homepage="https://github.com/Suwayomi/Suwayomi-Server",
        config_schema=[
            PluginConfigField(
                key="url",
                label="Endereço do Suwayomi-Server",
                type="text",
                default="http://127.0.0.1:4567",
                required=True,
                placeholder="http://127.0.0.1:4567",
            ),
            PluginConfigField(
                key="username",
                label="Usuário (opcional)",
                type="text",
                default="",
            ),
            PluginConfigField(
                key="password",
                label="Senha (opcional)",
                type="password",
                default="",
            ),
            PluginConfigField(
                key="only_downloaded",
                label="Mostrar apenas capítulos já baixados no Suwayomi",
                type="boolean",
                default=False,
            ),
        ],
    )

    def _base_url(self) -> str:
        val = self.get_config("url") or os.environ.get("SUWAYOMI_URL", "http://127.0.0.1:4567")
        return str(val).rstrip("/")

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        user = str(self.get_config("username") or os.environ.get("SUWAYOMI_USER", "")).strip()
        pwd = str(self.get_config("password") or os.environ.get("SUWAYOMI_PASS", ""))
        if user:
            token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        return headers

    async def _graphql(self, queries: list[str], variables: dict[str, Any] | None = None) -> dict[str, Any]:
        endpoint = f"{self._base_url()}/api/graphql"
        last_err = ""
        async with httpx.AsyncClient(timeout=25.0) as client:
            for q in queries:
                resp = await client.post(
                    endpoint,
                    json={"query": q, "variables": variables or {}},
                    headers=self._headers(),
                )
                resp.raise_for_status()
                body = resp.json()
                if not body.get("errors") and body.get("data"):
                    return body["data"]
                errs = body.get("errors")
                if isinstance(errs, list) and errs and isinstance(errs[0], dict):
                    last_err = str(errs[0].get("message") or "Resposta inválida do servidor.")
                else:
                    last_err = str(errs or "Resposta inválida do servidor.")
        raise RuntimeError(f"Não foi possível consultar o Suwayomi-Server: {last_err}")

    def _abs_url(self, path: str | None) -> str | None:
        if not path:
            return None
        if path.startswith(("http://", "https://")):
            return path
        return urljoin(self._base_url() + "/", path.lstrip("/"))

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        data = await self._graphql([_LIBRARY_QUERY_V1, _LIBRARY_QUERY_V2])
        nodes = (data.get("mangas") or {}).get("nodes") or []
        q = query.strip().lower()

        results: list[ConnectorSearchItem] = []
        for m in nodes:
            title = str(m.get("title") or "")
            author = str(m.get("author") or "")
            desc = str(m.get("description") or "")
            if q and q not in title.lower() and q not in author.lower() and q not in desc.lower():
                continue
            results.append(
                ConnectorSearchItem(
                    work_id=str(m["id"]),
                    title=title,
                    author=author,
                    description=desc[:400],
                    cover_url=self._abs_url(m.get("thumbnailUrl")),
                    language="multi",
                )
            )
        return results

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        data = await self._graphql(
            [_CHAPTERS_QUERY, _CHAPTERS_QUERY_TOP],
            variables={"mangaId": int(work_id)},
        )
        manga = data.get("manga")
        if isinstance(manga, dict):
            nodes = (manga.get("chapters") or {}).get("nodes") or []
        else:
            nodes = (data.get("chapters") or {}).get("nodes") or []

        nodes = sorted(nodes, key=lambda c: (int(c.get("sourceOrder") or 0), float(c.get("chapterNumber") or 0)))
        only_dl = bool(self.get_config("only_downloaded", False))

        chapters: list[ConnectorChapterItem] = []
        for idx, ch in enumerate(nodes, start=1):
            if only_dl and not ch.get("isDownloaded"):
                continue
            num_val = ch.get("chapterNumber")
            if isinstance(num_val, (int, float)) and num_val >= 0:
                num_str = str(int(num_val)) if float(num_val).is_integer() else f"{float(num_val):g}"
            else:
                num_str = str(idx)
            pcount = ch.get("pageCount")
            dl_tag = "baixado" if ch.get("isDownloaded") else "remoto"
            hint = f"{pcount} págs ({dl_tag})" if pcount and pcount > 0 else dl_tag
            chapters.append(
                ConnectorChapterItem(
                    chapter_id=str(ch["id"]),
                    number=num_str,
                    title=str(ch.get("name") or f"Cap. {num_str}"),
                    format_hint=hint,
                )
            )
        return chapters

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        data = await self._graphql(
            [_FETCH_PAGES_MUTATION, _FETCH_PAGES_MUTATION_ALT],
            variables={"chapterId": int(chapter_id)},
        )
        payload = data.get("fetchChapterPages") or {}
        raw_pages = payload.get("pages") or []
        if not raw_pages:
            raise RuntimeError("Suwayomi-Server não retornou páginas para este capítulo.")

        auth_headers = {k: v for k, v in self._headers().items() if k == "Authorization"}
        pages: list[ConnectorPage] = []
        for idx, page_path in enumerate(raw_pages, start=1):
            full_url = self._abs_url(str(page_path))
            if not full_url:
                continue
            pages.append(
                ConnectorPage(
                    filename=f"{idx:04d}.png",
                    url=full_url,
                    headers=auth_headers,
                )
            )
        return ConnectorDownloadResult(pages=pages)
