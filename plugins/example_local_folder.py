"""
Plugin de exemplo do KomaHub (SDK Desacoplado com Configuração na UI).

Escaneia qualquer pasta local configurada pelo usuário (padrão: `data/inbox/`)
como um acervo pesquisável, importável e monitorável pela aba "Plugins & Monitor".
"""

from __future__ import annotations

from pathlib import Path

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    ConnectorPage,
    PluginConfigField,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem
from komahub.services.imaging import list_sorted_images, natural_sort_key
from komahub.services.importer import ARCHIVE_EXTENSIONS, infer_chapter_number


class LocalInboxPlugin(BaseConnector):
    manifest = PluginManifest(
        id="local_inbox_example",
        name="Pasta do Computador",
        version="1.1.0",
        description="Lê qualquer pasta de mangás no seu PC como fonte pesquisável e monitorável.",
        author="KomaHub",
        languages=["pt-BR", "multi"],
        builtin=False,
        supports_search=True,
        config_schema=[
            PluginConfigField(
                key="inbox_dir",
                label="Pasta das Obras",
                type="text",
                default="",
                placeholder="Vazio usa data/inbox ou informe ex: D:\\Mangas",
                description="Cada subpasta dentro deste diretório aparece como uma obra.",
            ),
        ],
    )

    def _inbox_dir(self) -> Path:
        custom = str(self.get_config("inbox_dir") or "").strip()
        if custom:
            inbox = Path(custom).expanduser().resolve()
        else:
            settings = self.context.get("settings")
            inbox = (settings.data_dir / "inbox") if settings else Path("data/inbox")
        inbox.mkdir(parents=True, exist_ok=True)
        return inbox

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        inbox = self._inbox_dir()
        q = query.strip().lower()
        results: list[ConnectorSearchItem] = []

        for entry in sorted(inbox.iterdir(), key=natural_sort_key):
            if not entry.is_dir():
                continue
            if q and q not in entry.name.lower():
                continue
            results.append(
                ConnectorSearchItem(
                    work_id=entry.name,
                    title=entry.name,
                    author="Acervo Local (Inbox)",
                    description=f"Pasta local detectada em {entry}",
                    language="pt-BR",
                )
            )
        return results

    def _safe_inbox_path(self, *parts: str) -> Path:
        inbox = self._inbox_dir().resolve()
        target = (inbox.joinpath(*parts)).resolve()
        if not target.is_relative_to(inbox):
            raise ValueError("Caminho inválido fora da pasta de inbox.")
        return target

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        try:
            work_dir = self._safe_inbox_path(work_id)
        except ValueError:
            return []
        if not work_dir.exists() or not work_dir.is_dir():
            return []

        chapters: list[ConnectorChapterItem] = []
        seq = 1
        for child in sorted(work_dir.iterdir(), key=natural_sort_key):
            if child.is_dir() and list_sorted_images(child):
                chapters.append(
                    ConnectorChapterItem(
                        chapter_id=child.name,
                        number=infer_chapter_number(child.name, fallback=str(seq), series_title=work_id),
                        title=child.name,
                        format_hint=f"{len(list_sorted_images(child))} imgs",
                    )
                )
                seq += 1
            elif child.is_file() and child.suffix.lower() in ARCHIVE_EXTENSIONS:
                chapters.append(
                    ConnectorChapterItem(
                        chapter_id=child.name,
                        number=infer_chapter_number(child.stem, fallback=str(seq), series_title=work_id),
                        title=child.stem,
                        format_hint=child.suffix.lstrip(".").upper(),
                    )
                )
                seq += 1
        return chapters

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        target = self._safe_inbox_path(work_id, chapter_id)
        if not target.exists():
            raise FileNotFoundError(f"Capítulo não encontrado no inbox: {target}")

        if target.is_file():
            return ConnectorDownloadResult(
                archive_bytes=target.read_bytes(),
                archive_filename=target.name,
            )

        pages = [
            ConnectorPage(filename=img.name, local_path=img)
            for img in list_sorted_images(target)
        ]
        return ConnectorDownloadResult(pages=pages)
