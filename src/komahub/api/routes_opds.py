from __future__ import annotations

import sqlite3
import tempfile
import threading
import zipfile
from collections import OrderedDict
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from komahub.models import OpdsBrowseOut, OpdsFeedCreate, OpdsFeedOut, OpdsImportRequest
from komahub.services.cbz_loader import list_cbz_image_entries
from komahub.services.converter import sanitize_filename
from komahub.services.imaging import get_preset, list_presets, list_sorted_images
from komahub.services.koreader_profile import generate_koreader_manga_profile_lua
from komahub.services.opds_client import browse_opds_url, import_from_opds
from komahub.services.opds_server import (
    FORMAT_MIME,
    OPDS_ACQ_MIME,
    OPDS_NAV_MIME,
    build_categories_feed,
    build_category_series_feed,
    build_chapter_cbz_file,
    build_exports_feed,
    build_opensearch_xml,
    build_or_get_cached_preset_chapter,
    build_presets_nav_feed,
    build_reading_list_detail_feed,
    build_reading_lists_feed,
    build_root_feed,
    build_series_detail_feed,
    build_series_list_feed,
    detect_lan_ip,
    make_qr_svg,
    stream_page_jpeg,
)

router = APIRouter(tags=["opds"])
_PSE_CBZ_INDEX_LOCK = threading.Lock()
_PSE_CBZ_INDEX_CACHE: OrderedDict[tuple[str, int, int], list[str]] = OrderedDict()
_PSE_CBZ_INDEX_MAX = 32


def _cached_cbz_entries(fpath: Path) -> list[str]:
    st = fpath.stat()
    key = (str(fpath.resolve()), st.st_mtime_ns, st.st_size)
    with _PSE_CBZ_INDEX_LOCK:
        cached = _PSE_CBZ_INDEX_CACHE.get(key)
        if cached is not None:
            _PSE_CBZ_INDEX_CACHE.move_to_end(key)
            return cached
    entries = list_cbz_image_entries(fpath)
    with _PSE_CBZ_INDEX_LOCK:
        _PSE_CBZ_INDEX_CACHE[key] = entries
        _PSE_CBZ_INDEX_CACHE.move_to_end(key)
        while len(_PSE_CBZ_INDEX_CACHE) > _PSE_CBZ_INDEX_MAX:
            _PSE_CBZ_INDEX_CACHE.popitem(last=False)
    return entries


def _base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


# ---- OPDS 1.2 Server endpoints (standard + dynamic on-the-fly preset feeds!) ----


@router.get("/opds")
def opds_root(request: Request):
    xml = build_root_feed(_base_url(request))
    return Response(content=xml, media_type=OPDS_NAV_MIME)


@router.get("/opds/opensearch.xml")
def opds_opensearch(request: Request):
    xml = build_opensearch_xml(_base_url(request))
    return Response(content=xml, media_type="application/opensearchdescription+xml")


@router.get("/opds/series")
def opds_series_list(request: Request):
    db = request.app.state.db
    xml = build_series_list_feed(db, _base_url(request))
    return Response(content=xml, media_type=OPDS_NAV_MIME)


@router.get("/opds/search")
def opds_search(request: Request, q: str = Query(default="")):
    db = request.app.state.db
    xml = build_series_list_feed(db, _base_url(request), query=q)
    return Response(content=xml, media_type=OPDS_NAV_MIME)


@router.get("/opds/exports")
def opds_exports_list(request: Request):
    db = request.app.state.db
    xml = build_exports_feed(db, _base_url(request))
    return Response(content=xml, media_type=OPDS_ACQ_MIME)


@router.get("/opds/presets")
def opds_presets_list(request: Request):
    db = request.app.state.db
    xml = build_presets_nav_feed(db, _base_url(request))
    return Response(content=xml, media_type=OPDS_NAV_MIME)


@router.get("/opds/preset/{preset_id}")
def opds_preset_series(request: Request, preset_id: str):
    db = request.app.state.db
    try:
        get_preset(preset_id, db=db)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    xml = build_series_list_feed(db, _base_url(request), preset_id=preset_id)
    return Response(content=xml, media_type=OPDS_NAV_MIME)


@router.get("/opds/preset/{preset_id}/series/{series_id}")
def opds_preset_series_detail(request: Request, preset_id: str, series_id: int):
    db = request.app.state.db
    try:
        get_preset(preset_id, db=db)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    xml = build_series_detail_feed(db, series_id, _base_url(request), preset_id=preset_id)
    if xml is None:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    return Response(content=xml, media_type=OPDS_ACQ_MIME)


@router.get("/opds/preset/{preset_id}/download/chapter/{chapter_id}")
def opds_preset_download_chapter(request: Request, preset_id: str, chapter_id: int):
    settings = request.app.state.settings
    db = request.app.state.db
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    try:
        cached_path, media_type, dl_name = build_or_get_cached_preset_chapter(settings, db, preset_id, chap)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FileResponse(cached_path, media_type=media_type, filename=dl_name)


@router.get("/opds/series/{series_id}")
def opds_series_detail(request: Request, series_id: int):
    db = request.app.state.db
    xml = build_series_detail_feed(db, series_id, _base_url(request))
    if xml is None:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    return Response(content=xml, media_type=OPDS_ACQ_MIME)


@router.get("/opds/download/export/{export_id}")
def opds_download_export(request: Request, export_id: int):
    db = request.app.state.db
    exp = db.get_export(export_id)
    if not exp:
        raise HTTPException(status_code=404, detail="Exportação não encontrada.")
    file_path = Path(exp["file_path"])
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Arquivo ausente no disco.")
    return FileResponse(
        file_path,
        media_type=FORMAT_MIME.get(exp["format"], "application/octet-stream"),
        filename=file_path.name,
    )


@router.get("/opds/download/chapter/{chapter_id}")
def opds_download_chapter_cbz(request: Request, chapter_id: int):
    settings = request.app.state.settings
    db = request.app.state.db
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    series = db.get_series(int(chap["series_id"]))
    series_name = series["title"] if series else "Manga"
    filename = sanitize_filename(f"{series_name} - Cap {chap['number']}") + ".cbz"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=settings.tmp_dir,
            prefix=f"opds_ch_{chapter_id}_",
            suffix=".cbz",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
        build_chapter_cbz_file(chap, tmp_path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        tmp_path,
        media_type=FORMAT_MIME["cbz"],
        filename=filename,
        background=BackgroundTask(tmp_path.unlink, missing_ok=True),
    )


# ---- OPDS Categories, Reading Lists & OPDS-PSE Page Streaming ----


@router.get("/opds/categories")
def opds_categories(request: Request):
    return Response(content=build_categories_feed(request.app.state.db, _base_url(request)), media_type=OPDS_NAV_MIME)


@router.get("/opds/categories/{category_id}")
def opds_category_series(request: Request, category_id: int):
    xml = build_category_series_feed(request.app.state.db, category_id, _base_url(request))
    if xml is None:
        raise HTTPException(status_code=404, detail="Categoria não encontrada.")
    return Response(content=xml, media_type=OPDS_NAV_MIME)


@router.get("/opds/reading-lists")
def opds_reading_lists(request: Request):
    return Response(content=build_reading_lists_feed(request.app.state.db, _base_url(request)), media_type=OPDS_NAV_MIME)


@router.get("/opds/reading-lists/{list_id}")
def opds_reading_list_detail(request: Request, list_id: int):
    xml = build_reading_list_detail_feed(request.app.state.db, list_id, _base_url(request))
    if xml is None:
        raise HTTPException(status_code=404, detail="Lista de leitura não encontrada.")
    return Response(content=xml, media_type=OPDS_ACQ_MIME)


@router.get("/opds/pse/chapter/{chapter_id}/page/{page_number}")
def opds_pse_chapter_page(
    request: Request,
    chapter_id: int,
    page_number: int,
    width: int | None = Query(default=None, ge=200, le=4000),
):
    chap = request.app.state.db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    images = list_sorted_images(Path(chap["folder_path"]))
    if page_number < 0 or page_number >= len(images):
        raise HTTPException(status_code=404, detail="Página fora do intervalo.")
    jpg = stream_page_jpeg(images[page_number], max_width=width)
    return Response(content=jpg, media_type="image/jpeg")


@router.get("/opds/pse/export/{export_id}/page/{page_number}")
def opds_pse_export_page(
    request: Request,
    export_id: int,
    page_number: int,
    width: int | None = Query(default=None, ge=200, le=4000),
):
    exp = request.app.state.db.get_export(export_id)
    if not exp or exp["format"] != "cbz":
        raise HTTPException(status_code=404, detail="Exportação CBZ não encontrada.")
    fpath = Path(exp["file_path"])
    if not fpath.exists():
        raise HTTPException(status_code=404, detail="Arquivo ausente.")
    try:
        img_names = _cached_cbz_entries(fpath)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if page_number < 0 or page_number >= len(img_names):
        raise HTTPException(status_code=404, detail="Página fora do intervalo.")
    with zipfile.ZipFile(fpath, "r") as zf:
        raw = zf.read(img_names[page_number])
    jpg = stream_page_jpeg(raw, max_width=width)
    return Response(content=jpg, media_type="image/jpeg")


# ---- KOReader 1-Click Manga Profile Generator ----


@router.get("/api/koreader/profile.lua")
def download_koreader_profile(name: str = Query(default="KomaHub Manga RTL")):
    lua_content = generate_koreader_manga_profile_lua(profile_name=name)
    return Response(
        content=lua_content.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="komahub_manga_profile.lua"'},
    )


# ---- OPDS Client & LAN Info endpoints (consumed by Web UI) ----


@router.get("/api/opds/server-info")
def opds_server_info(request: Request):
    settings = request.app.state.settings
    db = request.app.state.db
    lan_ip = detect_lan_ip()
    port = request.url.port or settings.port
    opds_url = f"http://{lan_ip}:{port}/opds"
    kosync_url = f"http://{lan_ip}:{port}/kosync"
    web_url = f"http://{lan_ip}:{port}"
    dynamic_presets = [
        {
            "id": p.id,
            "name": p.name,
            "format": p.default_output_format.value.upper(),
            "opds_url": f"http://{lan_ip}:{port}/opds/preset/{p.id}",
        }
        for p in list_presets(db=db)
    ]
    return {
        "lan_ip": lan_ip,
        "port": port,
        "opds_url": opds_url,
        "kosync_url": kosync_url,
        "web_url": web_url,
        "local_opds_url": f"{_base_url(request)}/opds",
        "dynamic_presets": dynamic_presets,
        "qr_svg": make_qr_svg(opds_url),
    }


@router.get("/api/opds/feeds", response_model=list[OpdsFeedOut])
def list_opds_feeds(request: Request):
    db = request.app.state.db
    rows = db.list_opds_feeds()
    return [
        OpdsFeedOut(
            id=int(r["id"]),
            name=r["name"],
            url=r["url"],
            has_auth=bool(r.get("username")),
            created_at=r["created_at"],
        )
        for r in rows
    ]


@router.post("/api/opds/feeds", response_model=OpdsFeedOut, status_code=201)
def create_opds_feed(request: Request, payload: OpdsFeedCreate):
    db = request.app.state.db
    try:
        r = db.create_opds_feed(
            name=payload.name,
            url=payload.url,
            username=payload.username,
            password=payload.password,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Já existe um catálogo OPDS com essa URL.") from exc
    return OpdsFeedOut(
        id=int(r["id"]),
        name=r["name"],
        url=r["url"],
        has_auth=bool(r.get("username")),
        created_at=r["created_at"],
    )


@router.delete("/api/opds/feeds/{feed_id}")
def delete_opds_feed(request: Request, feed_id: int):
    db = request.app.state.db
    if not db.delete_opds_feed(feed_id):
        raise HTTPException(status_code=404, detail="Catálogo OPDS não encontrado.")
    return {"deleted": True, "feed_id": feed_id}


@router.get("/api/opds/browse", response_model=OpdsBrowseOut)
async def browse_external_opds(
    request: Request,
    url: str = Query(min_length=5),
    feed_id: int | None = Query(default=None),
):
    db = request.app.state.db
    username = ""
    password = ""
    if feed_id is not None:
        feed = db.get_opds_feed(feed_id)
        if feed:
            username = feed.get("username") or ""
            password = feed.get("password") or ""
    try:
        return await browse_opds_url(url, username=username, password=password)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Falha ao ler catálogo OPDS: {exc}") from exc


@router.post("/api/opds/import")
async def import_opds_item(request: Request, payload: OpdsImportRequest):
    settings = request.app.state.settings
    db = request.app.state.db
    try:
        return await import_from_opds(settings, db, payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Falha ao importar item OPDS: {exc}") from exc
