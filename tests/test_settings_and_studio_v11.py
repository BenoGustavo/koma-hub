from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from komahub.config import Settings
from komahub.main import create_app


def test_user_settings_persistence_reset_validation_and_studio_assets(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    with TestClient(app) as client:
        # Defaults
        r0 = client.get("/api/settings")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["theme"] == "sumi"
        assert d0["accent"] == "vermilion"
        assert d0["grid_density"] == "comfortable"
        assert d0["show_dashboard_stats"] is True
        assert d0["reader_auto_next_chapter"] is True

        # Partial update
        r1 = client.put(
            "/api/settings",
            json={
                "theme": "washi",
                "accent": "indigo",
                "grid_density": "large",
                "show_dashboard_stats": False,
                "reader_default_mode": "panel_rtl",
                "reader_default_filter": "sepia",
                "converter_default_format": "kepub",
                "converter_default_max_mb": 180.0,
                "server_display_name": "Meu KomaHub",
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["theme"] == "washi"
        assert d1["accent"] == "indigo"
        assert d1["grid_density"] == "large"
        assert d1["show_dashboard_stats"] is False
        assert d1["reader_default_mode"] == "panel_rtl"
        assert d1["converter_default_max_mb"] == 180.0
        assert d1["server_display_name"] == "Meu KomaHub"

        # Verify persisted & clearing max_mb
        r2 = client.put("/api/settings", json={"clear_converter_max_mb": True})
        assert r2.status_code == 200
        assert r2.json()["converter_default_max_mb"] is None
        assert r2.json()["theme"] == "washi"

        # Validation rejects unknown theme
        r_bad = client.put("/api/settings", json={"theme": "invalid_theme"})
        assert r_bad.status_code == 422

        # Reset restores defaults
        r_reset = client.post("/api/settings/reset")
        assert r_reset.status_code == 200
        assert r_reset.json()["theme"] == "sumi"
        assert r_reset.json()["accent"] == "vermilion"

        # System info endpoint
        sys_info = client.get("/api/settings/system").json()
        assert sys_info["version"] == "1.1.0"
        assert sys_info["libraries_count"] >= 1
        assert sys_info["profiles_count"] >= 1

        # Static Ink & Studio Design System assets served cleanly
        html = client.get("/").text
        assert "/static/design-system.css" in html
        assert "/static/logo.svg" in html
        assert client.get("/static/design-system.css").status_code == 200
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/logo.svg").status_code == 200
