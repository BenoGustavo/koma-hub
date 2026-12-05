from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx

from komahub.config import Settings
from komahub.connectors.registry import ConnectorRegistry
from komahub.models import PluginInstallRequest, PluginRepoItemOut

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _resolve_local_path(url_or_path: str) -> Path | None:
    if url_or_path.lower().startswith("file://"):
        parsed = urlparse(url_or_path)
        raw_path = unquote(parsed.path)
        # On Windows, file:///C:/foo -> /C:/foo
        if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
            raw_path = raw_path[1:]
        return Path(raw_path)
    if "://" not in url_or_path:
        return Path(url_or_path).expanduser()
    return None


async def _fetch_bytes(url_or_path: str) -> bytes:
    local = _resolve_local_path(url_or_path)
    if local is not None:
        resolved = local.resolve()
        if not resolved.exists() or not resolved.is_file():
            raise FileNotFoundError(f"Arquivo não encontrado: {resolved}")
        return resolved.read_bytes()

    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(url_or_path)
        resp.raise_for_status()
        return resp.content


def _resolve_entry_url(index_url: str, entry_url: str) -> str:
    if "://" in entry_url:
        return entry_url
    local_idx = _resolve_local_path(index_url)
    if local_idx is not None:
        return str((local_idx.resolve().parent / entry_url).resolve())
    return urljoin(index_url, entry_url)


async def fetch_plugin_repo_catalog(
    index_url: str,
    registry: ConnectorRegistry,
) -> dict[str, Any]:
    """Fetch and parse a user-supplied `index.json` plugin repository manifest."""
    raw = await _fetch_bytes(index_url)
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("plugins"), list):
        raise ValueError("O arquivo index.json precisa conter um objeto com lista 'plugins'.")

    installed_map = {m.id: m.version for m in registry.list_manifests()}
    items: list[PluginRepoItemOut] = []

    for entry in payload["plugins"]:
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("entry_url"):
            continue
        pid = str(entry["id"]).strip()
        resolved_entry = _resolve_entry_url(index_url, str(entry["entry_url"]).strip())
        items.append(
            PluginRepoItemOut(
                id=pid,
                name=str(entry.get("name") or pid),
                version=str(entry.get("version") or "1.0.0"),
                description=str(entry.get("description") or ""),
                author=str(entry.get("author") or "Community"),
                languages=[str(x) for x in (entry.get("languages") or ["multi"])],
                kind=str(entry.get("kind") or ("cli_manifest" if resolved_entry.endswith(".plugin.json") else "python")),
                entry_url=resolved_entry,
                sha256=str(entry.get("sha256") or "").strip().lower(),
                installed=pid in installed_map,
                installed_version=installed_map.get(pid, ""),
            )
        )

    return {
        "name": str(payload.get("name") or index_url),
        "description": str(payload.get("description") or ""),
        "index_url": index_url,
        "plugins": [i.model_dump() for i in items],
    }


async def install_plugin_from_repo(
    settings: Settings,
    registry: ConnectorRegistry,
    req: PluginInstallRequest,
) -> dict[str, Any]:
    """Download, verify SHA-256 (if provided), install into ./plugins/, and reload the connector registry."""
    safe_id = _SAFE_ID_RE.sub("_", req.id.strip().lower()).strip("_")
    if not safe_id or safe_id.startswith("_"):
        raise ValueError("ID de plugin inválido.")

    content = await _fetch_bytes(req.entry_url)
    actual_sha = hashlib.sha256(content).hexdigest().lower()
    expected_sha = req.sha256.strip().lower()
    if expected_sha and actual_sha != expected_sha:
        raise ValueError(f"Falha na verificação SHA-256! Esperado {expected_sha[:12]}..., recebido {actual_sha[:12]}...")

    ext = ".plugin.json" if req.kind == "cli_manifest" else ".py"
    settings.plugins_dir.mkdir(parents=True, exist_ok=True)
    target = (settings.plugins_dir / f"{safe_id}{ext}").resolve()

    # Path traversal guard
    if target.parent != settings.plugins_dir.resolve():
        raise ValueError("Caminho de destino inválido fora da pasta de plugins.")

    if req.kind == "cli_manifest":
        # Validate JSON structure before saving
        json.loads(content.decode("utf-8"))

    target.write_bytes(content)
    registry.reload()
    return {
        "installed": True,
        "file": target.name,
        "sha256": actual_sha,
        "connectors": [m.model_dump() for m in registry.list_manifests()],
        "errors": [e.model_dump() for e in registry.load_errors],
    }


def uninstall_plugin_file(
    settings: Settings,
    registry: ConnectorRegistry,
    source_file: str,
) -> dict[str, Any]:
    if not source_file or source_file == "builtin" or "/" in source_file or "\\" in source_file or ".." in source_file:
        raise ValueError("Arquivo de plugin inválido ou conector integrado não removível.")
    target = (settings.plugins_dir / source_file).resolve()
    if target.parent != settings.plugins_dir.resolve() or not target.exists():
        raise FileNotFoundError(f"Plugin '{source_file}' não encontrado.")
    target.unlink()
    registry.reload()
    return {
        "uninstalled": True,
        "file": source_file,
        "connectors": [m.model_dump() for m in registry.list_manifests()],
    }
