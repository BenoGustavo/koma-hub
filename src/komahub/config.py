from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _default_project_root() -> Path:
    env_root = os.environ.get("KOMAHUB_HOME")
    if env_root:
        return Path(env_root).resolve()
    # When running from repo root or editable install: src/komahub/config.py -> repo root
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "pyproject.toml").exists():
        return candidate
    return Path.cwd().resolve()


@dataclass
class Settings:
    project_root: Path = field(default_factory=_default_project_root)
    data_dir: Path | None = None
    plugins_dir: Path | None = None
    host: str = field(default_factory=lambda: os.environ.get("KOMAHUB_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(os.environ.get("KOMAHUB_PORT", "8765")))

    def __post_init__(self) -> None:
        self.project_root = Path(self.project_root).resolve()
        if self.data_dir is None:
            env_data = os.environ.get("KOMAHUB_DATA_DIR")
            self.data_dir = Path(env_data).resolve() if env_data else (self.project_root / "data")
        else:
            self.data_dir = Path(self.data_dir).resolve()

        if self.plugins_dir is None:
            env_plugins = os.environ.get("KOMAHUB_PLUGINS_DIR")
            self.plugins_dir = Path(env_plugins).resolve() if env_plugins else (self.project_root / "plugins")
        else:
            self.plugins_dir = Path(self.plugins_dir).resolve()

    @property
    def library_dir(self) -> Path:
        return self.data_dir / "library"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def covers_dir(self) -> Path:
        return self.data_dir / "covers"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def watch_dir(self) -> Path:
        return self.data_dir / "watch"

    @property
    def opds_cache_dir(self) -> Path:
        return self.data_dir / "cache" / "opds"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models" / "bubbles"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "komahub.db"

    def ensure_directories(self) -> None:
        for d in (
            self.data_dir,
            self.library_dir,
            self.exports_dir,
            self.covers_dir,
            self.tmp_dir,
            self.watch_dir,
            self.opds_cache_dir,
            self.models_dir,
            self.plugins_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
