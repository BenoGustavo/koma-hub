from __future__ import annotations

import io
import json
import platform
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from komahub import __version__
from komahub.api.routes_bubbles import is_loopback, reject_unc
from komahub.services.native_picker import PickerBusyError, PickerUnavailableError, pick_native_path
from komahub.models import (
    BookmarkCreate,
    BookmarkOut,
    BulkSeriesActionRequest,
    CategoryCreate,
    CategoryOut,
    ConvertRequest,
    CoverFromPageRequest,
    FavoriteToggleRequest,
    JobOut,
    LibraryCreate,
    LibraryOut,
    MarkReadRequest,
    ProfileCreate,
    ProfileOut,
    ReadingListCreate,
    ReadingListItemAdd,
    ReadingListOut,
    ReadingListReorder,
    SeriesCategoriesUpdate,
    UserPreferences,
    UserPreferencesUpdate,
    VolumeAutoAssignRequest,
    VolumeCoverFromPageRequest,
    VolumeExportRequest,
)
from komahub.services.imaging import list_sorted_images, make_cover_thumbnail
from komahub.services.metadata import fetch_and_apply_volume_covers

router = APIRouter(prefix="/api", tags=["collections"])


def resolve_profile_id(request: Request) -> int:
    raw = request.headers.get("x-komahub-profile") or request.query_params.get("profile_id")
    if raw and str(raw).isdigit():
        pid = int(raw)
        if request.app.state.db.get_profile(pid):
            return pid
    return 1


def cleanup_chapter_opds_cache(settings, chapter_ids: list[int]) -> None:
    if not chapter_ids or not settings.opds_cache_dir.exists():
        return
    for cid in chapter_ids:
        for cached in settings.opds_cache_dir.glob(f"*/ch_{cid}.*"):
            cached.unlink(missing_ok=True)


def delete_series_with_files(settings, db, series: dict) -> None:
    sid = int(series["id"])
    chapter_ids = [int(c["id"]) for c in db.list_chapters(sid)]
    db.delete_series(sid)
    shutil.rmtree(settings.library_dir / f"series_{sid}", ignore_errors=True)
    shutil.rmtree(settings.exports_dir / f"series_{sid}", ignore_errors=True)
    if series.get("cover_path"):
        Path(series["cover_path"]).unlink(missing_ok=True)
    if settings.covers_dir.exists():
        for vol_cover in settings.covers_dir.glob(f"series_{sid}_vol_*"):
            vol_cover.unlink(missing_ok=True)
    cleanup_chapter_opds_cache(settings, chapter_ids)


# ---- Libraries ----


@router.get("/libraries", response_model=list[LibraryOut])
def list_libraries(request: Request):
    return request.app.state.db.list_libraries()


@router.post("/libraries", response_model=LibraryOut, status_code=201)
def create_library(request: Request, payload: LibraryCreate):
    try:
        return request.app.state.db.create_library(
            name=payload.name,
            description=payload.description,
            default_direction=payload.default_direction.value,
            root_path=payload.root_path,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Já existe uma biblioteca com este nome.") from exc


@router.delete("/libraries/{library_id}")
def delete_library(request: Request, library_id: int):
    if library_id == 1:
        raise HTTPException(status_code=400, detail="Não é possível excluir a biblioteca principal.")
    if not request.app.state.db.delete_library(library_id):
        raise HTTPException(status_code=404, detail="Biblioteca não encontrada.")
    return {"deleted": True, "library_id": library_id}


# ---- Categories / Collections ----


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(request: Request):
    return request.app.state.db.list_categories()


@router.post("/categories", response_model=CategoryOut, status_code=201)
def create_category(request: Request, payload: CategoryCreate):
    try:
        return request.app.state.db.create_category(name=payload.name, color=payload.color)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Já existe uma categoria com este nome.") from exc


@router.delete("/categories/{category_id}")
def delete_category(request: Request, category_id: int):
    if not request.app.state.db.delete_category(category_id):
        raise HTTPException(status_code=404, detail="Categoria não encontrada.")
    return {"deleted": True, "category_id": category_id}


@router.put("/series/{series_id}/categories")
def set_series_categories(request: Request, series_id: int, payload: SeriesCategoriesUpdate):
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    cats = db.set_series_categories(series_id, payload.category_ids)
    return {"series_id": series_id, "categories": cats}


# ---- Ordered Reading Lists ----


@router.get("/reading-lists", response_model=list[ReadingListOut])
def list_reading_lists(request: Request):
    return request.app.state.db.list_reading_lists()


@router.post("/reading-lists", response_model=ReadingListOut, status_code=201)
def create_reading_list(request: Request, payload: ReadingListCreate):
    try:
        return request.app.state.db.create_reading_list(name=payload.name, description=payload.description)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Já existe uma lista de leitura com este nome.") from exc


@router.get("/reading-lists/{list_id}", response_model=ReadingListOut)
def get_reading_list(request: Request, list_id: int):
    rl = request.app.state.db.get_reading_list(list_id)
    if not rl:
        raise HTTPException(status_code=404, detail="Lista de leitura não encontrada.")
    return rl


@router.delete("/reading-lists/{list_id}")
def delete_reading_list(request: Request, list_id: int):
    if not request.app.state.db.delete_reading_list(list_id):
        raise HTTPException(status_code=404, detail="Lista de leitura não encontrada.")
    return {"deleted": True, "list_id": list_id}


@router.post("/reading-lists/{list_id}/items", response_model=ReadingListOut)
def add_reading_list_item(request: Request, list_id: int, payload: ReadingListItemAdd):
    db = request.app.state.db
    if not db.get_reading_list(list_id):
        raise HTTPException(status_code=404, detail="Lista de leitura não encontrada.")
    if not db.get_series(payload.series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    return db.add_reading_list_item(
        list_id=list_id,
        series_id=payload.series_id,
        chapter_id=payload.chapter_id,
        note=payload.note,
    )


@router.put("/reading-lists/{list_id}/reorder", response_model=ReadingListOut)
def reorder_reading_list(request: Request, list_id: int, payload: ReadingListReorder):
    rl = request.app.state.db.reorder_reading_list_items(list_id, payload.item_ids)
    if not rl:
        raise HTTPException(status_code=404, detail="Lista de leitura não encontrada.")
    return rl


@router.delete("/reading-lists/{list_id}/items/{item_id}")
def remove_reading_list_item(request: Request, list_id: int, item_id: int):
    if not request.app.state.db.remove_reading_list_item(list_id, item_id):
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    return {"deleted": True, "item_id": item_id}


# ---- Multi-User Local Profiles ----


@router.get("/profiles", response_model=list[ProfileOut])
def list_profiles(request: Request):
    return request.app.state.db.list_profiles()


@router.post("/profiles", response_model=ProfileOut, status_code=201)
def create_profile(request: Request, payload: ProfileCreate):
    try:
        return request.app.state.db.create_profile(name=payload.name, color=payload.color)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Já existe um perfil com este nome.") from exc


@router.delete("/profiles/{profile_id}")
def delete_profile(request: Request, profile_id: int):
    if profile_id == 1:
        raise HTTPException(status_code=400, detail="Não é possível remover o perfil principal.")
    if not request.app.state.db.delete_profile(profile_id):
        raise HTTPException(status_code=404, detail="Perfil não encontrado.")
    return {"deleted": True, "profile_id": profile_id}


# ---- Mark Read / Unread ----


@router.post("/chapters/{chapter_id}/read")
def mark_chapter_read_route(request: Request, chapter_id: int, payload: MarkReadRequest):
    pid = resolve_profile_id(request)
    res = request.app.state.db.mark_chapter_read(chapter_id, read=payload.read, profile_id=pid)
    if not res:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    return res


@router.post("/series/{series_id}/read")
def mark_series_read_route(request: Request, series_id: int, payload: MarkReadRequest):
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    pid = resolve_profile_id(request)
    count = db.mark_series_read(series_id, read=payload.read, profile_id=pid)
    return {"series_id": series_id, "read": payload.read, "chapters_updated": count}


# ---- Custom Cover Upload & Set Page as Cover ----


@router.post("/series/{series_id}/cover/upload")
async def upload_series_cover(request: Request, series_id: int, file: UploadFile = File(...)):
    settings = request.app.state.settings
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=settings.tmp_dir,
            prefix=f"custom_cover_{series_id}_",
            suffix=".img",
            delete=False,
        ) as tf:
            tmp = Path(tf.name)
            while chunk := await file.read(1024 * 1024):
                tf.write(chunk)
        dest = settings.covers_dir / f"series_{series_id}.jpg"
        make_cover_thumbnail(tmp, dest)
        updated = db.update_series(series_id, cover_path=str(dest))
        return updated
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Imagem de capa inválida: {exc}") from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


@router.post("/series/{series_id}/cover/from-page")
def set_cover_from_page(request: Request, series_id: int, payload: CoverFromPageRequest):
    settings = request.app.state.settings
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    chap = db.get_chapter(payload.chapter_id)
    if not chap or int(chap["series_id"]) != series_id:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado nesta série.")
    images = list_sorted_images(Path(chap["folder_path"]))
    if payload.page_index >= len(images):
        raise HTTPException(status_code=400, detail="Índice de página fora do intervalo.")
    dest = settings.covers_dir / f"series_{series_id}.jpg"
    make_cover_thumbnail(images[payload.page_index], dest)
    return db.update_series(series_id, cover_path=str(dest))


# ---- Recent Updates Timeline, Reading Stats & Full Library Backup ----


@router.get("/updates/recent")
def get_recent_updates(
    request: Request,
    limit: int = Query(default=30, ge=1, le=200),
    library_id: int | None = Query(default=None),
):
    return request.app.state.db.list_recent_updates(limit=limit, library_id=library_id)


@router.get("/stats")
def get_reading_stats(request: Request):
    pid = resolve_profile_id(request)
    return request.app.state.db.get_reading_stats(profile_id=pid)


@router.get("/backup/export")
def export_library_backup(request: Request):
    """Download a complete portable backup ZIP containing SQLite DB + JSON metadata snapshot."""
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode exportar o backup completo do banco de dados.",
        )
    settings = request.app.state.settings
    db = request.app.state.db

    snapshot = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "libraries": db.list_libraries(),
        "categories": db.list_categories(),
        "profiles": db.list_profiles(),
        "reading_lists": db.list_reading_lists(),
        "series": db.list_series(),
        "opds_feeds": [
            {"id": f["id"], "name": f["name"], "url": f["url"]} for f in db.list_opds_feeds()
        ],
        "plugin_repos": db.list_plugin_repos(),
        "custom_presets": db.list_custom_presets(),
        "watches": db.list_series_watches(),
        "export_targets": db.list_export_targets(),
    }

    # Create a consistent online SQLite backup into an isolated temp file
    with tempfile.NamedTemporaryFile(
        dir=settings.tmp_dir,
        prefix="backup_komahub_",
        suffix=".db",
        delete=False,
    ) as tf:
        tmp_db = Path(tf.name)
    buf = io.BytesIO()
    try:
        with db.connect() as src_conn:
            dst_conn = sqlite3.connect(str(tmp_db))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(tmp_db, arcname="komahub.db")
            zf.writestr("metadata_snapshot.json", json.dumps(snapshot, ensure_ascii=False, indent=2))
    finally:
        tmp_db.unlink(missing_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="komahub_backup_{stamp}.zip"'},
    )


# ---- User Preferences & System Info (v1.1 Settings) ----

USER_PREFERENCES_KV = "user_preferences"


def _load_preferences(db) -> UserPreferences:
    raw = db.get_kv(USER_PREFERENCES_KV)
    if isinstance(raw, dict):
        try:
            return UserPreferences(**raw)
        except Exception:
            pass
    return UserPreferences()


@router.get("/settings", response_model=UserPreferences)
def get_user_settings(request: Request):
    return _load_preferences(request.app.state.db)


@router.put("/settings", response_model=UserPreferences)
def update_user_settings(request: Request, payload: UserPreferencesUpdate):
    db = request.app.state.db
    current = _load_preferences(db).model_dump()
    patch = payload.model_dump(exclude_unset=True)
    clear_max = bool(patch.pop("clear_converter_max_mb", False))
    for key, val in patch.items():
        if val is not None:
            current[key] = val
    if clear_max:
        current["converter_default_max_mb"] = None
    validated = UserPreferences(**current)
    db.set_kv(USER_PREFERENCES_KV, validated.model_dump(mode="json"))
    return validated


@router.post("/settings/reset", response_model=UserPreferences)
def reset_user_settings(request: Request):
    defaults = UserPreferences()
    request.app.state.db.set_kv(USER_PREFERENCES_KV, defaults.model_dump(mode="json"))
    return defaults


@router.get("/settings/system")
def get_system_info(request: Request):
    settings = request.app.state.settings
    db = request.app.state.db
    db_size = settings.db_path.stat().st_size if settings.db_path.exists() else 0
    return {
        "version": __version__,
        "python_version": platform.python_version(),
        "platform": platform.system(),
        "data_dir": str(settings.data_dir),
        "plugins_dir": str(settings.plugins_dir),
        "watch_dir": str(settings.watch_dir),
        "db_size_bytes": db_size,
        "libraries_count": len(db.list_libraries()),
        "categories_count": len(db.list_categories()),
        "profiles_count": len(db.list_profiles()),
        "plugins_count": len(request.app.state.registry.list_manifests()),
    }


# ---- v1.2: Tankōbon Volume Builder, Per-Volume Covers, Favorites, Bookmarks & Bulk Actions ----

_SAFE_VOL_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_vol_slug(vol: str) -> str:
    return _SAFE_VOL_RE.sub("_", vol.strip()) or "vol"


@router.get("/series/{series_id}/volumes")
def get_series_volumes(request: Request, series_id: int):
    res = request.app.state.db.get_series_volumes(series_id)
    if not res:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    return res


@router.post("/series/{series_id}/volumes/auto-assign")
def auto_assign_series_volumes(request: Request, series_id: int, payload: VolumeAutoAssignRequest):
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    db.auto_assign_volumes(
        series_id,
        chapters_per_volume=payload.chapters_per_volume,
        start_volume=payload.start_volume,
        overwrite_existing=payload.overwrite_existing,
    )
    return db.get_series_volumes(series_id)


class VolumeCoversAutoFetchRequest(BaseModel):
    overwrite_existing: bool = False
    query: str | None = Field(default=None, max_length=200)


@router.post("/series/{series_id}/volumes/covers/auto-fetch")
async def auto_fetch_series_volume_covers(
    request: Request,
    series_id: int,
    payload: VolumeCoversAutoFetchRequest | None = None,
):
    settings = request.app.state.settings
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    req = payload or VolumeCoversAutoFetchRequest()
    try:
        return await fetch_and_apply_volume_covers(
            settings,
            db,
            series_id,
            overwrite_existing=req.overwrite_existing,
            query_override=req.query,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao buscar capas de volumes: {exc}") from exc


@router.get("/series/{series_id}/volumes/{volume}/cover")
def get_volume_cover_file(request: Request, series_id: int, volume: str):
    rec = request.app.state.db.get_volume_cover(series_id, volume)
    if not rec or not rec.get("cover_path"):
        raise HTTPException(status_code=404, detail="Capa do volume não encontrada.")
    fp = Path(rec["cover_path"])
    if not fp.exists():
        raise HTTPException(status_code=404, detail="Arquivo de capa ausente.")
    return FileResponse(fp, media_type="image/jpeg")


@router.post("/series/{series_id}/volumes/{volume}/cover/upload")
async def upload_volume_cover(request: Request, series_id: int, volume: str, file: UploadFile = File(...)):
    settings = request.app.state.settings
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    slug = _safe_vol_slug(volume)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=settings.tmp_dir,
            prefix=f"vol_cover_{series_id}_{slug}_",
            suffix=".img",
            delete=False,
        ) as tf:
            tmp = Path(tf.name)
            while chunk := await file.read(1024 * 1024):
                tf.write(chunk)
        dest = settings.covers_dir / f"series_{series_id}_vol_{slug}.jpg"
        make_cover_thumbnail(tmp, dest, max_size=(900, 1350))
        return db.set_volume_cover(series_id, volume, str(dest))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Imagem de capa inválida: {exc}") from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


@router.post("/series/{series_id}/volumes/{volume}/cover/from-page")
def set_volume_cover_from_page(
    request: Request,
    series_id: int,
    volume: str,
    payload: VolumeCoverFromPageRequest,
):
    settings = request.app.state.settings
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    chap = db.get_chapter(payload.chapter_id)
    if not chap or int(chap["series_id"]) != series_id:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado nesta série.")
    images = list_sorted_images(Path(chap["folder_path"]))
    if payload.page_index >= len(images):
        raise HTTPException(status_code=400, detail="Página fora do intervalo.")
    slug = _safe_vol_slug(volume)
    dest = settings.covers_dir / f"series_{series_id}_vol_{slug}.jpg"
    make_cover_thumbnail(images[payload.page_index], dest, max_size=(900, 1350))
    return db.set_volume_cover(series_id, volume, str(dest))


@router.post("/series/{series_id}/volumes/{volume}/export", response_model=JobOut, status_code=202)
def export_single_volume(
    request: Request,
    series_id: int,
    volume: str,
    payload: VolumeExportRequest,
):
    db = request.app.state.db
    jobs = request.app.state.jobs
    vol_data = db.get_series_volumes(series_id)
    if not vol_data:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    target = next((v for v in vol_data["volumes"] if v["volume"] == volume.strip()), None)
    if not target or not target["chapter_ids"]:
        raise HTTPException(status_code=404, detail=f"Volume '{volume}' não encontrado.")
    req = ConvertRequest(
        series_id=series_id,
        chapter_ids=target["chapter_ids"],
        output_format=payload.output_format,
        preset_id=payload.preset_id,
        export_title=target["title"],
        volume=target["volume"],
        generate_bubbles=payload.generate_bubbles,
        bubble_confidence=payload.bubble_confidence,
        include_free_text=payload.include_free_text,
    )
    return jobs.submit_convert(req)


@router.post("/series/{series_id}/volumes/export-all", status_code=202)
def export_series_volumes(request: Request, series_id: int, payload: VolumeExportRequest):
    db = request.app.state.db
    jobs = request.app.state.jobs
    vol_data = db.get_series_volumes(series_id)
    if not vol_data:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    candidates = [
        v for v in vol_data["volumes"]
        if v["chapter_ids"] and (not payload.only_complete or v["is_complete"])
    ]
    if not candidates:
        raise HTTPException(
            status_code=400,
            detail="Nenhum volume pronto para exportar (organize os capítulos em volumes primeiro).",
        )
    queued: list[dict] = []
    for v in candidates:
        job = jobs.submit_convert(
            ConvertRequest(
                series_id=series_id,
                chapter_ids=v["chapter_ids"],
                output_format=payload.output_format,
                preset_id=payload.preset_id,
                export_title=v["title"],
                volume=v["volume"],
                generate_bubbles=payload.generate_bubbles,
                bubble_confidence=payload.bubble_confidence,
                include_free_text=payload.include_free_text,
            )
        )
        queued.append(job.model_dump())
    return {"enqueued_count": len(queued), "jobs": queued}


@router.post("/series/{series_id}/favorite")
def toggle_series_favorite(request: Request, series_id: int, payload: FavoriteToggleRequest):
    db = request.app.state.db
    if not db.get_series(series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    pid = resolve_profile_id(request)
    fav = db.set_series_favorite(series_id, favorite=payload.favorite, profile_id=pid)
    return {"series_id": series_id, "is_favorite": fav}


@router.get("/bookmarks", response_model=list[BookmarkOut])
def list_bookmarks_route(
    request: Request,
    series_id: int | None = Query(default=None),
    chapter_id: int | None = Query(default=None),
):
    pid = resolve_profile_id(request)
    return request.app.state.db.list_bookmarks(profile_id=pid, series_id=series_id, chapter_id=chapter_id)


@router.post("/bookmarks", response_model=BookmarkOut, status_code=201)
def create_bookmark_route(request: Request, payload: BookmarkCreate):
    db = request.app.state.db
    if not db.get_series(payload.series_id) or not db.get_chapter(payload.chapter_id):
        raise HTTPException(status_code=404, detail="Série ou capítulo não encontrado.")
    pid = resolve_profile_id(request)
    return db.create_bookmark(
        series_id=payload.series_id,
        chapter_id=payload.chapter_id,
        page_index=payload.page_index,
        note=payload.note,
        profile_id=pid,
    )


@router.delete("/bookmarks/{bookmark_id}")
def delete_bookmark_route(request: Request, bookmark_id: int):
    pid = resolve_profile_id(request)
    if not request.app.state.db.delete_bookmark(bookmark_id, profile_id=pid):
        raise HTTPException(status_code=404, detail="Marcador não encontrado.")
    return {"deleted": True, "bookmark_id": bookmark_id}


@router.post("/series/bulk")
def bulk_series_action(request: Request, payload: BulkSeriesActionRequest):
    settings = request.app.state.settings
    db = request.app.state.db
    pid = resolve_profile_id(request)
    affected = 0
    for sid in set(payload.series_ids):
        ser = db.get_series(sid, profile_id=pid)
        if not ser:
            continue
        if payload.action == "mark_read":
            db.mark_series_read(sid, read=True, profile_id=pid)
        elif payload.action == "mark_unread":
            db.mark_series_read(sid, read=False, profile_id=pid)
        elif payload.action == "favorite":
            db.set_series_favorite(sid, favorite=True, profile_id=pid)
        elif payload.action == "unfavorite":
            db.set_series_favorite(sid, favorite=False, profile_id=pid)
        elif payload.action == "set_library" and payload.library_id:
            db.update_series(sid, library_id=payload.library_id)
        elif payload.action == "add_category" and payload.category_id:
            existing_cats = set(ser.get("categories") or [])
            existing_cats.add(payload.category_id)
            db.set_series_categories(sid, list(existing_cats))
        elif payload.action == "delete":
            delete_series_with_files(settings, db, ser)
        affected += 1
    return {"action": payload.action, "affected": affected}


class NativePickPathRequest(BaseModel):
    mode: Literal["directory", "file"] = "directory"
    initial_dir: str | None = None
    title: str | None = Field(default=None, max_length=120)


@router.post("/system/pick-path")
def system_pick_native_path(request: Request, payload: NativePickPathRequest):
    """Open the native OS Explorer/Finder dialog on the local host (loopback only)."""
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="O seletor nativo de arquivos/pastas só está disponível a partir do próprio computador (localhost).",
        )
    if payload.initial_dir:
        reject_unc(payload.initial_dir)
    try:
        selected = pick_native_path(
            mode=payload.mode,
            title=payload.title or "",
            initial_dir=payload.initial_dir,
        )
    except PickerBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PickerUnavailableError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    return {"path": selected or "", "cancelled": not bool(selected)}
