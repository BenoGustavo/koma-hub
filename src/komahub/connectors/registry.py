from __future__ import annotations

import importlib.util
import inspect
import json
from pathlib import Path
from typing import Any

from komahub.config import Settings
from komahub.connectors.base import BaseConnector
from komahub.connectors.cli_adapter import CliJsonRpcConnector
from komahub.connectors.internet_archive import InternetArchiveComicsConnector
from komahub.connectors.opds_connector import UnifiedOpdsConnector
from komahub.db import Database
from komahub.models import ConnectorManifestOut, PluginErrorOut


class ConnectorRegistry:
    """
    Loads built-in open connectors and dynamically discovers both:
    - Python drop-in plugins (`plugins/*.py`)
    - Language-agnostic isolated CLI / JSON-RPC plugins (`plugins/*.plugin.json`)
    """

    def __init__(self, settings: Settings, db: Database | None = None) -> None:
        self.settings = settings
        self.db = db
        self._connectors: dict[str, BaseConnector] = {}
        self._source_files: dict[str, str] = {}
        self.load_errors: list[PluginErrorOut] = []
        self.reload()

    def reload(self) -> None:
        self._connectors.clear()
        self._source_files.clear()
        self.load_errors.clear()

        context = {"settings": self.settings, "db": self.db}
        for cls in (InternetArchiveComicsConnector, UnifiedOpdsConnector):
            instance = cls(context=context)
            self._connectors[instance.manifest.id] = instance
            self._source_files[instance.manifest.id] = "builtin"

        plugins_dir = self.settings.plugins_dir
        if not plugins_dir or not plugins_dir.exists():
            return

        # 1. Load CLI/JSON-RPC manifests first and record helper script files they own
        claimed_scripts: set[str] = set()
        for json_file in sorted(plugins_dir.glob("*.plugin.json")):
            if json_file.name.startswith("_"):
                continue
            self._load_cli_plugin(json_file, context, claimed_scripts)

        # 2. Load Python BaseConnector plugins (skipping private `_` files and CLI helper scripts)
        for py_file in sorted(plugins_dir.glob("*.py")):
            if py_file.name.startswith("_") or py_file.name in claimed_scripts:
                continue
            self._load_python_plugin(py_file, context)

    def _load_python_plugin(self, py_file: Path, context: dict[str, Any]) -> None:
        module_name = f"komahub_user_plugin_{py_file.stem}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, py_file)
            if spec is None or spec.loader is None:
                raise RuntimeError("Não foi possível carregar spec do módulo.")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            found = False
            for _, obj in inspect.getmembers(module, inspect.isclass):
                if issubclass(obj, BaseConnector) and obj is not BaseConnector and obj.__module__ == module_name:
                    instance = obj(context=context)
                    if not getattr(instance, "manifest", None) or not instance.manifest.id:
                        raise ValueError(f"Classe {obj.__name__} não define manifest.id válido.")
                    self._connectors[instance.manifest.id] = instance
                    self._source_files[instance.manifest.id] = py_file.name
                    found = True

            if not found:
                self.load_errors.append(
                    PluginErrorOut(
                        file=py_file.name,
                        error="Nenhuma subclasse de BaseConnector encontrada neste arquivo.",
                    )
                )
        except Exception as exc:
            self.load_errors.append(PluginErrorOut(file=py_file.name, error=str(exc)))

    def _load_cli_plugin(self, json_file: Path, context: dict[str, Any], claimed_scripts: set[str]) -> None:
        try:
            spec = json.loads(json_file.read_text(encoding="utf-8"))
            if not isinstance(spec, dict) or not spec.get("id"):
                raise ValueError("Manifesto .plugin.json inválido (campo 'id' obrigatório).")
            for token in spec.get("command") or []:
                if isinstance(token, str) and token.endswith(".py"):
                    claimed_scripts.add(Path(token).name)
            instance = CliJsonRpcConnector(json_file, spec, context=context)
            self._connectors[instance.manifest.id] = instance
            self._source_files[instance.manifest.id] = json_file.name
        except Exception as exc:
            self.load_errors.append(PluginErrorOut(file=json_file.name, error=str(exc)))

    def list_manifests(self) -> list[ConnectorManifestOut]:
        return [
            conn.manifest.to_model(source_file=self._source_files.get(cid, ""))
            for cid, conn in self._connectors.items()
        ]

    def get(self, connector_id: str) -> BaseConnector | None:
        return self._connectors.get(connector_id)

    def get_source_file(self, connector_id: str) -> str:
        return self._source_files.get(connector_id, "")
