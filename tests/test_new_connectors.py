from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from komahub.config import Settings
from komahub.main import create_app

REPO_PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def test_builtin_and_dropin_connectors_load_cleanly(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    for fname in (
        "example_local_folder.py",
        "komga_local.py",
        "suwayomi_local.py",
        "kavita_local.py",
        "stump_local.py",
        "_template_http_connector.py",
    ):
        shutil.copy2(REPO_PLUGINS / fname, plugins_dir / fname)

    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=plugins_dir)
    app = create_app(settings)
    client = TestClient(app)

    res = client.get("/api/plugins")
    assert res.status_code == 200
    body = res.json()
    assert body["errors"] == []

    ids = {c["id"] for c in body["connectors"]}
    assert "internet_archive_comics" in ids
    assert "saved_opds_catalogs" in ids
    assert "local_inbox_example" in ids
    assert "komga_local" in ids
    assert "suwayomi_local" in ids
    assert "kavita_local" in ids
    assert "stump_local" in ids
    # Underscore-prefixed template must not be auto-loaded
    assert "template_http_connector" not in ids
