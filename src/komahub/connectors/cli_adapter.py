from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from komahub.connectors.base import (
    BaseConnector,
    ConnectorDownloadResult,
    ConnectorPage,
    PluginConfigField,
    PluginManifest,
)
from komahub.models import ConnectorChapterItem, ConnectorSearchItem


class CliJsonRpcConnector(BaseConnector):
    """
    Language-agnostic isolated connector adapter (`*.plugin.json`).

    Runs an external executable/script (Python, Node.js, Go, Rust, etc.) as an isolated
    child process communicating via a single JSON object on stdin -> JSON object on stdout.
    """

    def __init__(
        self,
        manifest_path: Path,
        spec: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(context=context)
        self.manifest_path = manifest_path
        self.base_dir = manifest_path.parent
        raw_cmd = spec.get("command")
        if not isinstance(raw_cmd, list) or not raw_cmd:
            raise ValueError("Manifesto .plugin.json precisa definir 'command' como lista não vazia.")
        self.command_template = [str(c) for c in raw_cmd]
        self.timeout_seconds = max(3, min(120, int(spec.get("timeout_seconds", 30))))

        schema_fields: list[PluginConfigField] = []
        for f in spec.get("config_schema") or []:
            if isinstance(f, dict) and f.get("key"):
                schema_fields.append(
                    PluginConfigField(
                        key=str(f["key"]),
                        label=str(f.get("label") or f["key"]),
                        type=str(f.get("type") or "text"),
                        default=f.get("default", ""),
                        required=bool(f.get("required", False)),
                        placeholder=str(f.get("placeholder") or ""),
                        description=str(f.get("description") or ""),
                        options=[str(o) for o in (f.get("options") or [])],
                    )
                )

        self.manifest = PluginManifest(
            id=str(spec["id"]).strip(),
            name=str(spec.get("name") or spec["id"]),
            version=str(spec.get("version") or "1.0.0"),
            description=str(spec.get("description") or "Conector externo isolado via CLI/JSON-RPC."),
            author=str(spec.get("author") or "Community"),
            languages=[str(x) for x in (spec.get("languages") or ["multi"])],
            builtin=False,
            supports_search=bool(spec.get("supports_search", True)),
            homepage=str(spec.get("homepage") or ""),
            runtime="cli_jsonrpc",
            config_schema=schema_fields,
        )

    def _resolve_command(self) -> list[str]:
        resolved: list[str] = []
        for idx, token in enumerate(self.command_template):
            if token == "{python}":
                resolved.append(sys.executable)
            elif token.startswith("./") or token.startswith(".\\"):
                resolved.append(str((self.base_dir / token).resolve()))
            elif idx > 0 and (self.base_dir / token).exists():
                resolved.append(str((self.base_dir / token).resolve()))
            else:
                resolved.append(token)
        return resolved

    def _run_rpc_sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        cmd = self._resolve_command()
        stdin_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        proc = subprocess.run(
            cmd,
            input=stdin_bytes,
            capture_output=True,
            cwd=str(self.base_dir),
            timeout=self.timeout_seconds,
            shell=False,
        )
        if proc.returncode != 0:
            err_msg = proc.stderr.decode("utf-8", errors="replace").strip() or f"Exit code {proc.returncode}"
            raise RuntimeError(f"Plugin CLI '{self.manifest.id}' falhou: {err_msg}")

        stdout_text = proc.stdout.decode("utf-8", errors="replace").strip()
        if not stdout_text:
            raise RuntimeError(f"Plugin CLI '{self.manifest.id}' retornou saída vazia.")
        try:
            data = json.loads(stdout_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Plugin CLI '{self.manifest.id}' não retornou JSON válido: {exc}") from exc

        if not isinstance(data, dict):
            raise RuntimeError(f"Plugin CLI '{self.manifest.id}' deve retornar um objeto JSON.")
        if data.get("error"):
            raise RuntimeError(str(data["error"]))
        return data

    async def _rpc(self, action: str, **kwargs: Any) -> dict[str, Any]:
        payload = {"action": action, "config": self.get_all_config(), **kwargs}
        return await asyncio.to_thread(self._run_rpc_sync, payload)

    async def search(self, query: str, page: int = 1) -> list[ConnectorSearchItem]:
        data = await self._rpc("search", query=query, page=page)
        items = data.get("items") or []
        return [
            ConnectorSearchItem(
                work_id=str(it["work_id"]),
                title=str(it.get("title") or it["work_id"]),
                author=str(it.get("author") or ""),
                description=str(it.get("description") or ""),
                cover_url=it.get("cover_url"),
                language=str(it.get("language") or "multi"),
                extra=dict(it.get("extra") or {}),
            )
            for it in items
            if isinstance(it, dict) and it.get("work_id")
        ]

    async def list_chapters(self, work_id: str) -> list[ConnectorChapterItem]:
        data = await self._rpc("list_chapters", work_id=work_id)
        chapters = data.get("chapters") or []
        return [
            ConnectorChapterItem(
                chapter_id=str(ch["chapter_id"]),
                number=str(ch.get("number") or "1"),
                title=str(ch.get("title") or ""),
                volume=ch.get("volume"),
                language=str(ch.get("language") or "multi"),
                format_hint=str(ch.get("format_hint") or ""),
                extra=dict(ch.get("extra") or {}),
            )
            for ch in chapters
            if isinstance(ch, dict) and ch.get("chapter_id")
        ]

    async def fetch_chapter(self, work_id: str, chapter_id: str) -> ConnectorDownloadResult:
        data = await self._rpc("fetch_chapter", work_id=work_id, chapter_id=chapter_id)
        if data.get("archive_url"):
            return ConnectorDownloadResult(
                archive_url=str(data["archive_url"]),
                archive_filename=str(data.get("archive_filename") or "chapter.cbz"),
                archive_headers={str(k): str(v) for k, v in (data.get("archive_headers") or {}).items()},
            )
        if data.get("archive_path"):
            p = Path(str(data["archive_path"])).expanduser()
            if not p.is_absolute():
                p = (self.base_dir / p).resolve()
            return ConnectorDownloadResult(
                archive_bytes=p.read_bytes(),
                archive_filename=p.name,
            )

        pages: list[ConnectorPage] = []
        for idx, pg in enumerate(data.get("pages") or [], start=1):
            if not isinstance(pg, dict):
                continue
            fname = str(pg.get("filename") or f"{idx:04d}.png")
            local_p = None
            if pg.get("local_path"):
                lp = Path(str(pg["local_path"])).expanduser()
                local_p = lp if lp.is_absolute() else (self.base_dir / lp).resolve()
            pages.append(
                ConnectorPage(
                    filename=fname,
                    local_path=local_p,
                    url=pg.get("url"),
                    headers={str(k): str(v) for k, v in (pg.get("headers") or {}).items()},
                )
            )
        return ConnectorDownloadResult(pages=pages)
