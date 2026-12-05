from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from komahub.models import (
    ConnectorChapterItem,
    ConnectorManifestOut,
    ConnectorSearchItem,
    PluginConfigFieldOut,
)


@dataclass
class PluginConfigField:
    """Declarative field rendered automatically as a form input in KomaHub's Web UI."""

    key: str
    label: str
    type: str = "text"  # text, password, number, boolean, select
    default: Any = ""
    required: bool = False
    placeholder: str = ""
    description: str = ""
    options: list[str] = field(default_factory=list)

    def to_model(self) -> PluginConfigFieldOut:
        return PluginConfigFieldOut(
            key=self.key,
            label=self.label,
            type=self.type,
            default=self.default,
            required=self.required,
            placeholder=self.placeholder,
            description=self.description,
            options=list(self.options),
        )


@dataclass
class PluginManifest:
    """Metadata describing an external or built-in source connector."""

    id: str
    name: str
    version: str = "1.0.0"
    description: str = ""
    author: str = "Community"
    languages: list[str] = field(default_factory=lambda: ["multi"])
    builtin: bool = False
    supports_search: bool = True
    homepage: str = ""
    runtime: str = "python"  # python | cli_jsonrpc
    config_schema: list[PluginConfigField] = field(default_factory=list)

    def to_model(self, source_file: str = "") -> ConnectorManifestOut:
        return ConnectorManifestOut(
            id=self.id,
            name=self.name,
            version=self.version,
            description=self.description,
            author=self.author,
            languages=list(self.languages),
            builtin=self.builtin,
            supports_search=self.supports_search,
            homepage=self.homepage,
            source_file=source_file,
            runtime=self.runtime,
            config_schema=[f.to_model() for f in self.config_schema],
        )


@dataclass
class ConnectorPage:
    """A single page returned by a connector (either raw bytes, local path, or HTTP URL)."""

    filename: str
    data: bytes | None = None
    local_path: Path | None = None
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class ConnectorDownloadResult:
    """Either a list of individual page images OR a single CBZ/ZIP/EPUB/PDF archive."""

    pages: list[ConnectorPage] = field(default_factory=list)
    archive_bytes: bytes | None = None
    archive_filename: str = "chapter.cbz"
    archive_url: str | None = None
    archive_headers: dict[str, str] = field(default_factory=dict)


class BaseConnector(ABC):
    """
    Decoupled KomaHub Connector Contract.

    To create a custom user plugin, drop a `.py` file (or `.plugin.json` CLI manifest)
    inside `./plugins/`. KomaHub discovers, configures, and loads it automatically.
    """

    manifest: PluginManifest

    def __init__(self, context: dict[str, Any] | None = None) -> None:
        self.context = context or {}

    def get_all_config(self) -> dict[str, Any]:
        """Return merged plugin configuration (schema defaults + saved SQLite settings)."""
        defaults = {f.key: f.default for f in self.manifest.config_schema}
        db = self.context.get("db")
        if db is not None:
            saved = db.get_plugin_settings(self.manifest.id)
            defaults.update({k: v for k, v in saved.items() if v is not None and v != ""})
        return defaults

    def get_config(self, key: str, default: Any = None) -> Any:
        cfg = self.get_all_config()
        val = cfg.get(key)
        if val is None or val == "":
            return default
        return val

    @abstractmethod
    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        """Return matching works/comics for the search query."""

    @abstractmethod
    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        """Return available chapters or volumes for a work_id."""

    @abstractmethod
    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        """Return pages or an archive (CBZ/ZIP/EPUB/PDF) for the chosen chapter."""
