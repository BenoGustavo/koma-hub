from __future__ import annotations

import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from komahub.config import Settings
from komahub.main import create_app
from komahub.services.opds_client import parse_opds2_json, parse_opds_atom


def _create_cbz(path: Path, pages: int = 2) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(1, pages + 1):
            img_path = path.parent / f"tmp_{i}.png"
            Image.new("RGB", (400, 600), (40 * i, 80, 120)).save(img_path)
            zf.write(img_path, arcname=f"{i:03d}.png")
            img_path.unlink()
    return path


def test_opds_server_feeds_and_atom_parser_roundtrip(tmp_path: Path):
    settings = Settings(project_root=tmp_path, data_dir=tmp_path / "data", plugins_dir=tmp_path / "plugins")
    app = create_app(settings)
    client = TestClient(app)

    cbz_file = _create_cbz(tmp_path / "Aventura - Cap 01.cbz", pages=3)
    res = client.post("/api/import/local", json={"path": str(cbz_file), "series_title": "Aventura"})
    assert res.status_code == 200
    series_id = res.json()["series"]["id"]
    chapter_id = res.json()["chapters"][0]["id"]

    # Create an optimized export too
    conv = client.post(
        "/api/convert",
        json={
            "series_id": series_id,
            "chapter_ids": [chapter_id],
            "output_format": "cbz",
            "preset_id": "koreader",
            "volume": "01",
        },
    )
    assert conv.status_code == 201

    # Root OPDS feed (Series, Categories, Reading Lists, Ready Exports, Dynamic Device Presets)
    r_root = client.get("/opds")
    assert r_root.status_code == 200
    parsed_root = parse_opds_atom(r_root.content, "http://testserver/opds")
    assert parsed_root.version == "1.2"
    assert len(parsed_root.entries) == 5

    # Series navigation feed
    r_series = client.get("/opds/series")
    assert r_series.status_code == 200
    parsed_series = parse_opds_atom(r_series.content, "http://testserver/opds/series")
    assert len(parsed_series.entries) == 1
    assert parsed_series.entries[0].title == "Aventura"
    assert parsed_series.entries[0].navigation_links

    # Series acquisition feed (should expose both converted export & on-the-fly chapter CBZ)
    r_detail = client.get(f"/opds/series/{series_id}")
    assert r_detail.status_code == 200
    parsed_detail = parse_opds_atom(r_detail.content, f"http://testserver/opds/series/{series_id}")
    assert len(parsed_detail.entries) == 2
    assert all(e.acquisition_links for e in parsed_detail.entries)

    # On-the-fly chapter CBZ download
    r_ch = client.get(f"/opds/download/chapter/{chapter_id}")
    assert r_ch.status_code == 200
    assert r_ch.headers["content-type"] == "application/vnd.comicbook+zip"
    assert len(r_ch.content) > 100

    # OpenSearch & search feed
    assert client.get("/opds/opensearch.xml").status_code == 200
    r_search = client.get("/opds/search?q=Avent")
    assert r_search.status_code == 200
    assert "Aventura" in r_search.text

    # Server info + QR SVG
    info = client.get("/api/opds/server-info").json()
    assert "/opds" in info["opds_url"]
    assert "<svg" in info["qr_svg"]


def test_opds2_json_parser():
    sample_opds2 = {
        "metadata": {"title": "Catalogo OPDS 2.0"},
        "links": [{"rel": "next", "href": "/opds2?page=2"}],
        "navigation": [{"title": "Mangás", "href": "/opds2/manga"}],
        "publications": [
            {
                "metadata": {"identifier": "pub-1", "title": "Obra Teste", "author": [{"name": "Autora X"}]},
                "images": [{"href": "/covers/1.jpg"}],
                "links": [{"href": "/dl/1.cbz", "type": "application/vnd.comicbook+zip"}],
            }
        ],
    }
    parsed = parse_opds2_json(sample_opds2, "https://example.org/opds2")
    assert parsed.version == "2.0"
    assert parsed.next_url == "https://example.org/opds2?page=2"
    assert len(parsed.entries) == 2
    assert parsed.entries[1].title == "Obra Teste"
    assert parsed.entries[1].author == "Autora X"
    assert parsed.entries[1].acquisition_links[0].href == "https://example.org/dl/1.cbz"
