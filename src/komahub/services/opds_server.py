from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree as ET

import segno

from komahub.config import Settings
from komahub.db import Database
from komahub.models import ImageEncoding, OutputFormat, ReadingDirection
from komahub.services.bubbles_core import (
    EMBEDDED_FILENAME,
    ENGINE_NAME,
    load_bubble_map,
    path_lock,
    transform_bubbles_for_page,
)
from komahub.services.converter import (
    ProcessedPage,
    _write_cbz,
    _write_epub3_fixed_layout,
    build_bubbles_json_bytes,
    build_comic_info_xml,
    sanitize_filename,
)
from komahub.services.imaging import (
    encode_image,
    get_preset,
    list_presets,
    list_sorted_images,
    process_page_image_with_meta,
)

ATOM_NS = "http://www.w3.org/2005/Atom"
OPDS_NS = "http://opds-spec.org/2010/catalog"
DC_NS = "http://purl.org/dc/terms/"
PSE_NS = "http://vaemendis.net/opds-pse/ns"

ET.register_namespace("", ATOM_NS)
ET.register_namespace("opds", OPDS_NS)
ET.register_namespace("dc", DC_NS)
ET.register_namespace("pse", PSE_NS)

OPDS_NAV_MIME = "application/atom+xml;profile=opds-catalog;kind=navigation"
OPDS_ACQ_MIME = "application/atom+xml;profile=opds-catalog;kind=acquisition"

FORMAT_MIME = {
    "cbz": "application/vnd.comicbook+zip",
    "epub": "application/epub+zip",
    "kepub": "application/epub+zip",
    "pdf": "application/pdf",
    "images_zip": "application/zip",
}


def detect_lan_ip() -> str:
    """Best-effort detection of the local LAN IPv4 address for KOReader Wi-Fi access."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        hostname = socket.gethostname()
        ip = socket.gethostbyname(hostname)
        if ip:
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def make_qr_svg(content: str) -> str:
    qr = segno.make(content, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=6, border=3, dark="#111318", light="#ffffff", xmldecl=False)
    return buf.getvalue().decode("utf-8")


def _atom_tag(name: str) -> str:
    return f"{{{ATOM_NS}}}{name}"


def _dc_tag(name: str) -> str:
    return f"{{{DC_NS}}}{name}"


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_feed_root(feed_id: str, title: str, self_href: str, base_url: str, kind: str = "navigation") -> ET.Element:
    feed = ET.Element(_atom_tag("feed"))
    ET.SubElement(feed, _atom_tag("id")).text = feed_id
    ET.SubElement(feed, _atom_tag("title")).text = title
    ET.SubElement(feed, _atom_tag("updated")).text = _iso_now()

    author = ET.SubElement(feed, _atom_tag("author"))
    ET.SubElement(author, _atom_tag("name")).text = "KomaHub"

    mime = OPDS_NAV_MIME if kind == "navigation" else OPDS_ACQ_MIME
    ET.SubElement(feed, _atom_tag("link"), {"rel": "self", "href": self_href, "type": mime})
    ET.SubElement(feed, _atom_tag("link"), {"rel": "start", "href": f"{base_url}/opds", "type": OPDS_NAV_MIME})
    ET.SubElement(
        feed,
        _atom_tag("link"),
        {
            "rel": "search",
            "href": f"{base_url}/opds/opensearch.xml",
            "type": "application/opensearchdescription+xml",
            "title": "Buscar no KomaHub",
        },
    )
    return feed


def _to_xml_bytes(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def build_opensearch_xml(base_url: str) -> bytes:
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">
  <ShortName>KomaHub</ShortName>
  <Description>Buscar séries na biblioteca local KomaHub</Description>
  <InputEncoding>UTF-8</InputEncoding>
  <OutputEncoding>UTF-8</OutputEncoding>
  <Url type="{OPDS_NAV_MIME}" template="{base_url}/opds/search?q={{searchTerms}}"/>
</OpenSearchDescription>
"""
    return xml.encode("utf-8")


def build_root_feed(base_url: str) -> bytes:
    feed = _build_feed_root("urn:komahub:root", "KomaHub - Biblioteca Local", f"{base_url}/opds", base_url, kind="navigation")

    sections = [
        (
            "urn:komahub:series",
            "Todas as Séries",
            "Navegue pelas séries da sua biblioteca e baixe capítulos ou volumes prontos.",
            f"{base_url}/opds/series",
            OPDS_NAV_MIME,
        ),
        (
            "urn:komahub:exports",
            "Exportações Prontas (Volumes Convertidos)",
            "Arquivos CBZ, EPUB, KEPUB e PDF já convertidos e otimizados.",
            f"{base_url}/opds/exports",
            OPDS_ACQ_MIME,
        ),
        (
            "urn:komahub:presets",
            "Otimização Sob Demanda (Por Dispositivo)",
            "Escolha seu e-reader (KOReader, Kobo, Kindle) e baixe qualquer capítulo já otimizado automaticamente sem passar pelo PC!",
            f"{base_url}/opds/presets",
            OPDS_NAV_MIME,
        ),
        (
            "urn:komahub:categories",
            "Categorias & Coleções",
            "Navegue pelas categorias personalizadas da sua biblioteca.",
            f"{base_url}/opds/categories",
            OPDS_NAV_MIME,
        ),
        (
            "urn:komahub:reading_lists",
            "Listas de Leitura",
            "Listas ordenadas de obras e arcos (ordem cronológica / spin-offs).",
            f"{base_url}/opds/reading-lists",
            OPDS_NAV_MIME,
        ),
    ]
    for entry_id, title, summary, href, link_type in sections:
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = entry_id
        ET.SubElement(entry, _atom_tag("title")).text = title
        ET.SubElement(entry, _atom_tag("updated")).text = _iso_now()
        ET.SubElement(entry, _atom_tag("content"), {"type": "text"}).text = summary
        ET.SubElement(entry, _atom_tag("link"), {"rel": "subsection", "href": href, "type": link_type})

    return _to_xml_bytes(feed)


def build_presets_nav_feed(db: Database, base_url: str) -> bytes:
    feed = _build_feed_root(
        "urn:komahub:presets",
        "KomaHub - Otimização Dinâmica por Dispositivo",
        f"{base_url}/opds/presets",
        base_url,
        kind="navigation",
    )
    for preset in list_presets(db=db):
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:preset:{preset.id}"
        ET.SubElement(entry, _atom_tag("title")).text = f"{preset.name} [{preset.default_output_format.value.upper()}]"
        ET.SubElement(entry, _atom_tag("updated")).text = _iso_now()
        ET.SubElement(entry, _atom_tag("content"), {"type": "text"}).text = preset.description
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {
                "rel": "subsection",
                "href": f"{base_url}/opds/preset/{quote(preset.id)}",
                "type": OPDS_NAV_MIME,
            },
        )
    return _to_xml_bytes(feed)


def build_series_list_feed(
    db: Database,
    base_url: str,
    query: str | None = None,
    preset_id: str | None = None,
) -> bytes:
    preset_label = f" [{preset_id}]" if preset_id else ""
    title = f"Busca: {query}" if query else f"KomaHub - Todas as Séries{preset_label}"
    if preset_id:
        self_href = f"{base_url}/opds/preset/{quote(preset_id)}"
    elif query:
        self_href = f"{base_url}/opds/search?q={quote(query)}"
    else:
        self_href = f"{base_url}/opds/series"

    feed = _build_feed_root(f"urn:komahub:series:{preset_id or 'all'}", title, self_href, base_url, kind="navigation")

    for s in db.list_series(query=query):
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:series:{s['id']}:{preset_id or 'raw'}"
        ET.SubElement(entry, _atom_tag("title")).text = s["title"]
        ET.SubElement(entry, _atom_tag("updated")).text = s["updated_at"]
        if s.get("author"):
            author_el = ET.SubElement(entry, _atom_tag("author"))
            ET.SubElement(author_el, _atom_tag("name")).text = s["author"]
        summary_parts = [f"{s['chapter_count']} capítulo(s)", f"{s['export_count']} exportação(ões)"]
        if preset_id:
            summary_parts.append(f"Otimização sob demanda: {preset_id}")
        if s.get("description"):
            summary_parts.append(s["description"][:240])
        ET.SubElement(entry, _atom_tag("content"), {"type": "text"}).text = " • ".join(summary_parts)

        if s.get("has_cover"):
            cover_href = f"{base_url}/api/series/{s['id']}/cover"
            ET.SubElement(entry, _atom_tag("link"), {"rel": "http://opds-spec.org/image", "href": cover_href, "type": "image/jpeg"})
            ET.SubElement(entry, _atom_tag("link"), {"rel": "http://opds-spec.org/image/thumbnail", "href": cover_href, "type": "image/jpeg"})

        detail_href = (
            f"{base_url}/opds/preset/{quote(preset_id)}/series/{s['id']}"
            if preset_id
            else f"{base_url}/opds/series/{s['id']}"
        )
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {"rel": "subsection", "href": detail_href, "type": OPDS_ACQ_MIME},
        )

    return _to_xml_bytes(feed)


def _append_export_entry(feed: ET.Element, exp: dict[str, Any], series: dict[str, Any] | None, base_url: str) -> None:
    entry = ET.SubElement(feed, _atom_tag("entry"))
    ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:export:{exp['id']}"
    ET.SubElement(entry, _atom_tag("title")).text = f"[{exp['format'].upper()}] {exp['title']}"
    ET.SubElement(entry, _atom_tag("updated")).text = exp["created_at"]
    if series and series.get("author"):
        a = ET.SubElement(entry, _atom_tag("author"))
        ET.SubElement(a, _atom_tag("name")).text = series["author"]
    ET.SubElement(entry, _dc_tag("language")).text = (series or {}).get("language") or "pt-BR"
    ET.SubElement(entry, _atom_tag("summary")).text = (
        f"Preset: {exp['preset_id']} | {exp['page_count']} páginas | {exp['file_size'] // 1024} KB"
    )
    if series and series.get("has_cover"):
        cover_href = f"{base_url}/api/series/{series['id']}/cover"
        ET.SubElement(entry, _atom_tag("link"), {"rel": "http://opds-spec.org/image", "href": cover_href, "type": "image/jpeg"})
        ET.SubElement(entry, _atom_tag("link"), {"rel": "http://opds-spec.org/image/thumbnail", "href": cover_href, "type": "image/jpeg"})

    mime = FORMAT_MIME.get(exp["format"], "application/octet-stream")
    ET.SubElement(
        entry,
        _atom_tag("link"),
        {
            "rel": "http://opds-spec.org/acquisition",
            "href": f"{base_url}/opds/download/export/{exp['id']}",
            "type": mime,
            "length": str(exp["file_size"]),
        },
    )
    if exp["format"] == "cbz" and int(exp.get("page_count") or 0) > 0:
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {
                "rel": "http://vaemendis.net/opds-pse/stream",
                "href": f"{base_url}/opds/pse/export/{exp['id']}/page/{{pageNumber}}",
                "type": "image/jpeg",
                f"{{{PSE_NS}}}count": str(exp["page_count"]),
            },
        )


def build_exports_feed(db: Database, base_url: str) -> bytes:
    feed = _build_feed_root("urn:komahub:exports", "KomaHub - Exportações Prontas", f"{base_url}/opds/exports", base_url, kind="acquisition")
    series_cache: dict[int, dict[str, Any] | None] = {}
    for exp in db.list_exports():
        sid = int(exp["series_id"])
        if sid not in series_cache:
            series_cache[sid] = db.get_series(sid)
        _append_export_entry(feed, exp, series_cache[sid], base_url)
    return _to_xml_bytes(feed)


def build_series_detail_feed(
    db: Database,
    series_id: int,
    base_url: str,
    preset_id: str | None = None,
) -> bytes | None:
    series = db.get_series(series_id)
    if not series:
        return None

    preset = get_preset(preset_id, db=db) if preset_id else None
    self_href = (
        f"{base_url}/opds/preset/{quote(preset_id)}/series/{series_id}"
        if preset_id
        else f"{base_url}/opds/series/{series_id}"
    )
    feed = _build_feed_root(
        f"urn:komahub:series:{series_id}:{preset_id or 'raw'}",
        f"{series['title']}" + (f" [{preset.name}]" if preset else ""),
        self_href,
        base_url,
        kind="acquisition",
    )

    # Pre-built exports (filter by preset if preset_id specified, or show all in default view)
    for exp in db.list_exports(series_id=series_id):
        if preset_id and exp.get("preset_id") != preset_id:
            continue
        _append_export_entry(feed, exp, series, base_url)

    # Chapters downloadable directly (raw CBZ OR dynamically optimized for the requested device preset!)
    for ch in db.list_chapters(series_id):
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:chapter:{ch['id']}:{preset_id or 'raw'}"
        label = f"Cap. {ch['number']}" + (f" - {ch['title']}" if ch.get("title") else "")
        if preset:
            fmt = preset.default_output_format.value
            tag = fmt.upper()
            ET.SubElement(entry, _atom_tag("title")).text = f"[{tag} {preset.id}] {series['title']} - {label}"
            ET.SubElement(entry, _atom_tag("summary")).text = (
                f"{ch['page_count']} págs • otimizado sob demanda para {preset.name} (com cache)"
            )
            dl_href = f"{base_url}/opds/preset/{quote(preset.id)}/download/chapter/{ch['id']}"
            dl_mime = FORMAT_MIME.get(fmt, FORMAT_MIME["cbz"])
        else:
            ET.SubElement(entry, _atom_tag("title")).text = f"[Original CBZ] {series['title']} - {label}"
            ET.SubElement(entry, _atom_tag("summary")).text = f"{ch['page_count']} páginas (gerado em CBZ sob demanda)"
            dl_href = f"{base_url}/opds/download/chapter/{ch['id']}"
            dl_mime = FORMAT_MIME["cbz"]

        ET.SubElement(entry, _atom_tag("updated")).text = ch["created_at"]
        if series.get("author"):
            a = ET.SubElement(entry, _atom_tag("author"))
            ET.SubElement(a, _atom_tag("name")).text = series["author"]
        if series.get("has_cover"):
            cover_href = f"{base_url}/api/series/{series['id']}/cover"
            ET.SubElement(entry, _atom_tag("link"), {"rel": "http://opds-spec.org/image/thumbnail", "href": cover_href, "type": "image/jpeg"})
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {"rel": "http://opds-spec.org/acquisition", "href": dl_href, "type": dl_mime},
        )
        if int(ch.get("page_count") or 0) > 0:
            ET.SubElement(
                entry,
                _atom_tag("link"),
                {
                    "rel": "http://vaemendis.net/opds-pse/stream",
                    "href": f"{base_url}/opds/pse/chapter/{ch['id']}/page/{{pageNumber}}",
                    "type": "image/jpeg",
                    f"{{{PSE_NS}}}count": str(ch["page_count"]),
                },
            )

    return _to_xml_bytes(feed)


def build_categories_feed(db: Database, base_url: str) -> bytes:
    feed = _build_feed_root("urn:komahub:categories", "KomaHub - Categorias", f"{base_url}/opds/categories", base_url, kind="navigation")
    for c in db.list_categories():
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:category:{c['id']}"
        ET.SubElement(entry, _atom_tag("title")).text = f"{c['name']} ({c['series_count']})"
        ET.SubElement(entry, _atom_tag("updated")).text = c["created_at"]
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {"rel": "subsection", "href": f"{base_url}/opds/categories/{c['id']}", "type": OPDS_NAV_MIME},
        )
    return _to_xml_bytes(feed)


def build_category_series_feed(db: Database, category_id: int, base_url: str) -> bytes | None:
    cat = db.get_category(category_id)
    if not cat:
        return None
    feed = _build_feed_root(
        f"urn:komahub:category:{category_id}",
        f"Categoria: {cat['name']}",
        f"{base_url}/opds/categories/{category_id}",
        base_url,
        kind="navigation",
    )
    for s in db.list_series(category_id=category_id):
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:series:{s['id']}"
        ET.SubElement(entry, _atom_tag("title")).text = s["title"]
        ET.SubElement(entry, _atom_tag("updated")).text = s["updated_at"]
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {"rel": "subsection", "href": f"{base_url}/opds/series/{s['id']}", "type": OPDS_ACQ_MIME},
        )
    return _to_xml_bytes(feed)


def build_reading_lists_feed(db: Database, base_url: str) -> bytes:
    feed = _build_feed_root(
        "urn:komahub:reading_lists",
        "KomaHub - Listas de Leitura",
        f"{base_url}/opds/reading-lists",
        base_url,
        kind="navigation",
    )
    for rl in db.list_reading_lists():
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:reading_list:{rl['id']}"
        ET.SubElement(entry, _atom_tag("title")).text = f"{rl['name']} ({rl['item_count']})"
        ET.SubElement(entry, _atom_tag("updated")).text = rl["created_at"]
        if rl.get("description"):
            ET.SubElement(entry, _atom_tag("content"), {"type": "text"}).text = rl["description"]
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {"rel": "subsection", "href": f"{base_url}/opds/reading-lists/{rl['id']}", "type": OPDS_ACQ_MIME},
        )
    return _to_xml_bytes(feed)


def build_reading_list_detail_feed(db: Database, list_id: int, base_url: str) -> bytes | None:
    rl = db.get_reading_list(list_id)
    if not rl:
        return None
    feed = _build_feed_root(
        f"urn:komahub:reading_list:{list_id}",
        f"Lista: {rl['name']}",
        f"{base_url}/opds/reading-lists/{list_id}",
        base_url,
        kind="acquisition",
    )
    for item in rl.get("items") or []:
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = f"urn:komahub:rlitem:{item['id']}"
        if item.get("chapter_id"):
            ET.SubElement(entry, _atom_tag("title")).text = f"#{item['position'] + 1} {item['series_title']} - Cap. {item['chapter_number']}"
            ET.SubElement(entry, _atom_tag("updated")).text = rl["created_at"]
            ET.SubElement(
                entry,
                _atom_tag("link"),
                {
                    "rel": "http://opds-spec.org/acquisition",
                    "href": f"{base_url}/opds/download/chapter/{item['chapter_id']}",
                    "type": FORMAT_MIME["cbz"],
                },
            )
        else:
            ET.SubElement(entry, _atom_tag("title")).text = f"#{item['position'] + 1} {item['series_title']}"
            ET.SubElement(entry, _atom_tag("updated")).text = rl["created_at"]
            ET.SubElement(
                entry,
                _atom_tag("link"),
                {"rel": "subsection", "href": f"{base_url}/opds/series/{item['series_id']}", "type": OPDS_ACQ_MIME},
            )
    return _to_xml_bytes(feed)


def stream_page_jpeg(image_bytes_or_path: Path | bytes, max_width: int | None = None) -> bytes:
    """Render a chapter/export page as a fast JPEG stream for OPDS-PSE clients."""
    from PIL import Image
    from komahub.services.imaging import normalize_image_mode, resize_fit

    if isinstance(image_bytes_or_path, Path):
        with Image.open(image_bytes_or_path) as raw:
            img = normalize_image_mode(raw)
    else:
        with Image.open(io.BytesIO(image_bytes_or_path)) as raw:
            img = normalize_image_mode(raw)

    if max_width and img.width > max_width:
        img = resize_fit(img, max_width=max_width, max_height=None)
    buf = io.BytesIO()
    save_img = img if img.mode in ("RGB", "L") else img.convert("RGB")
    save_img.save(buf, format="JPEG", quality=86, optimize=True)
    return buf.getvalue()


def build_chapter_cbz_file(chapter: dict[str, Any], out_path: Path) -> Path:
    """Stream chapter images + optional KomaBubbles.json directly into a CBZ file on disk."""
    folder = Path(chapter["folder_path"])
    images = list_sorted_images(folder)
    bubbles_path = folder / "bubbles.json"
    bmap = load_bubble_map(bubbles_path, expected_pages=len(images)) if bubbles_path.is_file() else None
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for idx, img_path in enumerate(images, start=1):
            zf.write(img_path, arcname=f"{idx:04d}{img_path.suffix.lower()}")
        if bmap is not None:
            zf.writestr(
                EMBEDDED_FILENAME,
                json.dumps(bmap, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            )
    return out_path


def _load_stamp(stamp_file: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(stamp_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _write_stamp_atomic(stamp_file: Path, stamp: dict[str, Any]) -> None:
    encoded = json.dumps(stamp, sort_keys=True, separators=(",", ":"))
    tmp_stamp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=stamp_file.parent,
            prefix=f".{stamp_file.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_stamp = Path(tmp_file.name)
            tmp_file.write(encoded)
        os.replace(tmp_stamp, stamp_file)
    except BaseException:
        if tmp_stamp is not None:
            tmp_stamp.unlink(missing_ok=True)
        raise


def build_or_get_cached_preset_chapter(
    settings: Settings,
    db: Database,
    preset_id: str,
    chapter: dict[str, Any],
) -> tuple[Path, str, str]:
    """
    Dynamically optimize a chapter for a target e-reader preset on-the-fly and cache it on disk.
    Eliminates manual PC pre-conversion for wireless KOReader / Kobo OPDS reading!
    Returns (cached_file_path, media_type, download_filename).
    """
    preset = get_preset(preset_id, db=db)
    series = db.get_series(int(chapter["series_id"])) or {"title": "Manga", "reading_direction": "rtl"}
    fmt = preset.default_output_format
    if fmt not in (OutputFormat.CBZ, OutputFormat.EPUB, OutputFormat.KEPUB):
        fmt = OutputFormat.CBZ

    ext_map = {OutputFormat.CBZ: "cbz", OutputFormat.EPUB: "epub", OutputFormat.KEPUB: "kepub.epub"}
    ext = ext_map[fmt]
    cache_dir = settings.opds_cache_dir / sanitize_filename(preset.id)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"ch_{chapter['id']}.{ext}"
    stamp_file = Path(f"{cache_file}.stamp.json")

    dl_name = sanitize_filename(f"{series['title']} - Cap {chapter['number']} [{preset.id}]") + f".{ext}"
    media_type = FORMAT_MIME.get(fmt.value, FORMAT_MIME["cbz"])

    # Serialize cache check + build per cache_file so concurrent OPDS requests do not duplicate work or race on os.replace
    with path_lock(cache_file):
        # Validate cache via nanosecond stamp covering preset, source images, and bubbles.json
        chap_folder = Path(chapter["folder_path"])
        images = list_sorted_images(chap_folder)
        bubbles_path = chap_folder / "bubbles.json"
        if bubbles_path.is_file():
            b_stat = bubbles_path.stat()
            bubbles_exists = True
            bubbles_mtime_ns = b_stat.st_mtime_ns
            bubbles_size = b_stat.st_size
        else:
            bubbles_exists = False
            bubbles_mtime_ns = 0
            bubbles_size = 0

        reading_dir = ReadingDirection(series.get("reading_direction") or preset.reading_direction.value)
        preset_hash = hashlib.sha256(
            json.dumps(preset.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        expected_stamp = {
            "preset_hash": preset_hash,
            "reading_direction": reading_dir.value,
            "image_count": len(images),
            "max_img_mtime_ns": max((p.stat().st_mtime_ns for p in images), default=0),
            "bubbles_exists": bubbles_exists,
            "bubbles_mtime_ns": bubbles_mtime_ns,
            "bubbles_size": bubbles_size,
        }
        if cache_file.is_file() and stamp_file.is_file() and _load_stamp(stamp_file) == expected_stamp:
            return cache_file, media_type, dl_name

        # Build optimized chapter file into cache (never invoke live AI detection here)
        encoding = preset.image_encoding
        if fmt in (OutputFormat.EPUB, OutputFormat.KEPUB) and encoding == ImageEncoding.WEBP:
            encoding = ImageEncoding.JPEG

        existing_bmap = (
            load_bubble_map(bubbles_path, expected_pages=len(images))
            if (fmt == OutputFormat.CBZ and bubbles_exists)
            else None
        )
        bubbles_engine = str(existing_bmap.get("engine") or ENGINE_NAME) if existing_bmap else ENGINE_NAME

        processed_pages: list[ProcessedPage] = []
        chap_label = f"Cap. {chapter['number']}" + (f" - {chapter['title']}" if chapter.get("title") else "")
        page_idx = 0
        first_in_ch = True

        for img_idx_1based, img_path in enumerate(images, start=1):
            ex_page = existing_bmap["pages"].get(str(img_idx_1based)) if existing_bmap else None
            variants = process_page_image_with_meta(
                img_path,
                auto_crop=preset.auto_crop,
                crop_black_borders=preset.crop_black_borders,
                crop_threshold=preset.crop_threshold,
                spread_mode=preset.spread_mode,
                remove_blank_pages=preset.remove_blank_pages,
                slice_webtoon=preset.slice_webtoon,
                panel_split=preset.panel_split,
                reading_direction=reading_dir,
                grayscale=preset.grayscale,
                preserve_color_pages=preset.preserve_color_pages,
                eink_4bit=preset.eink_4bit,
                dither=preset.dither,
                auto_levels=preset.auto_levels,
                anti_moire=preset.anti_moire,
                contrast=preset.contrast,
                gamma=preset.gamma,
                max_width=preset.target_width,
                max_height=preset.target_height,
            )
            for pil_img, meta in variants:
                bubbles_page: dict[str, Any] | None = None
                if fmt == OutputFormat.CBZ and isinstance(ex_page, dict):
                    projected = transform_bubbles_for_page(ex_page.get("bubbles", []), meta)
                    if projected is not None:
                        bubbles_page = dict(ex_page)
                        bubbles_page["w"] = pil_img.width
                        bubbles_page["h"] = pil_img.height
                        bubbles_page["spread"] = (pil_img.width / max(1, pil_img.height)) >= 1.25
                        bubbles_page["bubbles"] = projected
                        bubbles_page["edited"] = bool(ex_page.get("edited", False))
                data, iext, mime = encode_image(pil_img, encoding, quality=preset.quality)
                processed_pages.append(
                    ProcessedPage(
                        index=page_idx,
                        data=data,
                        ext=iext,
                        mime=mime,
                        width=pil_img.width,
                        height=pil_img.height,
                        chapter_label=chap_label,
                        is_chapter_start=first_in_ch,
                        est_bytes=len(data),
                        bubbles_page=bubbles_page,
                    )
                )
                first_in_ch = False
                page_idx += 1

        title = f"{series['title']} - {chap_label}"
        tmp_out: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=cache_file.parent,
                prefix=f".{cache_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_out = Path(tmp_file.name)
            if fmt == OutputFormat.CBZ:
                comic_info = build_comic_info_xml(series, title, chapter.get("volume"), [chapter], processed_pages, reading_dir)
                bubbles_json = (
                    build_bubbles_json_bytes(processed_pages, reading_dir.value, bubbles_engine)
                    if existing_bmap is not None
                    else None
                )
                _write_cbz(tmp_out, processed_pages, comic_info, bubbles_json=bubbles_json)
            else:
                _write_epub3_fixed_layout(
                    tmp_out,
                    series,
                    title,
                    processed_pages,
                    reading_dir,
                    kobo_kepub=(fmt == OutputFormat.KEPUB),
                )
            os.replace(tmp_out, cache_file)
        except BaseException:
            if tmp_out is not None:
                tmp_out.unlink(missing_ok=True)
            raise
        _write_stamp_atomic(stamp_file, expected_stamp)
        return cache_file, media_type, dl_name
