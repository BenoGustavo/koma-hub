"""
Plugin Stump Local (Servidor em Rust) para o KomaHub.

Conecta à sua instância pessoal do Stump usando os feeds oficiais OPDS v2.0 ou v1.2
com autenticação HTTP Basic Auth.
Configure direto na interface Web (Plugins & Monitor -> Stump Local -> Configurar).
"""

from __future__ import annotations

import base64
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


class StumpLocalPlugin(BaseConnector):
    manifest = PluginManifest(
        id="stump_local",
        name="Stump (Servidor Pessoal Rust)",
        version="1.0.0",
        description="Conecta à sua instância pessoal do Stump via OPDS v2.0 ou v1.2 (HTTP Basic Auth).",
        author="KomaHub SDK",
        languages=["multi"],
        builtin=False,
        supports_search=True,
        homepage="https://www.stumpapp.dev",
        config_schema=[
            PluginConfigField(
                key="url",
                label="URL do Servidor Stump",
                type="text",
                default="http://127.0.0.1:10801",
                required=True,
                placeholder="http://192.168.1.10:10801",
            ),
            PluginConfigField(
                key="opds_version",
                label="Versão OPDS do Stump",
                type="select",
                default="v2.0",
                options=["v2.0", "v1.2"],
            ),
            PluginConfigField(
                key="username",
                label="Usuário",
                type="text",
                default="",
                required=True,
            ),
            PluginConfigField(
                key="password",
                label="Senha",
                type="password",
                default="",
                required=True,
            ),
        ],
    )

    def _creds(self) -> tuple[str, str, str, str]:
        base = str(self.get_config("url") or os.environ.get("STUMP_URL", "http://127.0.0.1:10801")).rstrip("/")
        ver = str(self.get_config("opds_version") or "v2.0")
        user = str(self.get_config("username") or os.environ.get("STUMP_USER", "")).strip()
        pwd = str(self.get_config("password") or os.environ.get("STUMP_PASS", ""))
        return base, ver, user, pwd

    def _auth_headers(self, user: str, pwd: str) -> dict[str, str]:
        if not user:
            return {}
        token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        base, ver, user, pwd = self._creds()
        q = query.strip()
        if ver == "v2.0":
            candidates = (
                [f"{base}/opds/v2.0/search?query={quote(q)}", f"{base}/opds/v2.0/series", f"{base}/opds/v2.0/catalog"]
                if q
                else [f"{base}/opds/v2.0/series", f"{base}/opds/v2.0/catalog"]
            )
        else:
            candidates = (
                [f"{base}/opds/v1.2/books?search={quote(q)}", f"{base}/opds/v1.2/series", f"{base}/opds/v1.2/catalog"]
                if q
                else [f"{base}/opds/v1.2/series", f"{base}/opds/v1.2/catalog"]
            )

        feed = None
        last_exc: Exception | None = None
        for url in candidates:
            try:
                feed = await browse_opds_url(url, username=user, password=pwd)
                break
            except Exception as exc:
                last_exc = exc
        if feed is None:
            raise RuntimeError(f"Não foi possível conectar ao Stump em {base}: {last_exc}")

        ql = q.lower()
        results: list[ConnectorSearchItem] = []
        for entry in feed.entries:
            if ql and ql not in entry.title.lower() and ql not in (entry.summary or "").lower() and ql not in (entry.author or "").lower():
                continue
            if entry.navigation_links:
                results.append(
                    ConnectorSearchItem(
                        work_id=f"nav|{entry.navigation_links[0].href}",
                        title=entry.title,
                        author=entry.author or "Stump",
                        description=entry.summary[:400],
                        cover_url=entry.cover_url,
                    )
                )
            elif entry.acquisition_links:
                results.append(
                    ConnectorSearchItem(
                        work_id=f"acq|{entry.acquisition_links[0].href}",
                        title=entry.title,
                        author=entry.author or "Stump",
                        description=entry.summary[:400],
                        cover_url=entry.cover_url,
                    )
                )
        return results

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        _, _, user, pwd = self._creds()
        if "|" not in work_id:
            return []
        kind, href = work_id.split("|", 1)
        if kind == "acq":
            return [
                ConnectorChapterItem(
                    chapter_id=href,
                    number="1",
                    title=href.rsplit("/", 1)[-1] or "Stump Item",
                    format_hint="Stump",
                )
            ]

        feed = await browse_opds_url(href, username=user, password=pwd)
        chapters: list[ConnectorChapterItem] = []
        seq = 1
        for entry in feed.entries:
            if not entry.acquisition_links:
                continue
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
        return chapters

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        _, _, user, pwd = self._creds()
        fname = chapter_id.split("?")[0].rsplit("/", 1)[-1] or "stump_item.cbz"
        if "." not in fname:
            fname += ".cbz"
        return ConnectorDownloadResult(
            archive_url=chapter_id,
            archive_filename=fname,
            archive_headers=self._auth_headers(user, pwd),
        )
