from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse

from komahub.models import (
    ChapterOut,
    ChapterUpdate,
    ExportOut,
    LocalImportRequest,
    MetadataApplyRequest,
    MetadataCandidate,
    PageDeleteRequest,
    PagePanelsOut,
    PageReorderRequest,
    PageRotateRequest,
    SeriesCreate,
    SeriesDetailOut,
    SeriesHealthOut,
    SeriesOut,
    SeriesUpdate,
    WatchAutomationConfig,
    WatchAutomationStatusOut,
    WatchScanRequest,
)
from komahub.api.routes_bubbles import is_loopback, reject_unc
from komahub.api.routes_collections import resolve_profile_id
from komahub.services.health import inspect_series_health
from komahub.services.imaging import is_image_file, list_sorted_images
from komahub.services.importer import (
    ARCHIVE_EXTENSIONS,
    import_archive_file,
    import_image_bytes_as_chapter,
    import_local_path,
    inspect_local_path,
)
from komahub.services.metadata import apply_metadata_to_series, search_anilist_manga
from komahub.services.page_editor import (
    delete_chapter_pages,
    inspect_chapter_pages,
    reorder_chapter_pages,
    rotate_chapter_page,
)
from komahub.services.panels import detect_panels
from komahub.services.watcher import scan_watch_folder

router = APIRouter(prefix="/api", tags=["library"])


def _ctx(request: Request) -> tuple[Any, Any]:
    return request.app.state.settings, request.app.state.db


@router.get("/dashboard")
def get_dashboard(request: Request):
    _, db = _ctx(request)
    return db.get_dashboard_summary(profile_id=resolve_profile_id(request))


@router.get("/series", response_model=list[SeriesOut])
def list_series(
    request: Request,
    q: str | None = Query(default=None),
    library_id: int | None = Query(default=None),
    category_id: int | None = Query(default=None),
    tag: str | None = Query(default=None),
    language: str | None = Query(default=None),
    status: str | None = Query(default=None),
    read_status: str | None = Query(default=None),
    favorite_only: bool = Query(default=False),
    sort: str = Query(default="updated_desc"),
):
    _, db = _ctx(request)
    return db.list_series(
        query=q,
        library_id=library_id,
        category_id=category_id,
        tag=tag,
        language=language,
        status=status,
        read_status=read_status,
        favorite_only=favorite_only,
        sort=sort,
        profile_id=resolve_profile_id(request),
    )


@router.post("/series", response_model=SeriesOut, status_code=201)
def create_series(request: Request, payload: SeriesCreate):
    _, db = _ctx(request)
    return db.create_series(
        title=payload.title,
        author=payload.author,
        artist=payload.artist,
        description=payload.description,
        language=payload.language,
        reading_direction=payload.reading_direction.value,
        status=payload.status,
        library_id=payload.library_id,
        tags=payload.tags,
    )


@router.get("/series/{series_id}", response_model=SeriesDetailOut)
def get_series_detail(request: Request, series_id: int):
    _, db = _ctx(request)
    series = db.get_series(series_id, profile_id=resolve_profile_id(request))
    if not series:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    chapters = [ChapterOut(**c) for c in db.list_chapters(series_id)]
    exports = [ExportOut(**e) for e in db.list_exports(series_id=series_id)]
    return SeriesDetailOut(**series, chapters=chapters, exports=exports)


@router.patch("/series/{series_id}", response_model=SeriesOut)
def update_series(request: Request, series_id: int, payload: SeriesUpdate):
    _, db = _ctx(request)
    existing = db.get_series(series_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    data = payload.model_dump(exclude_unset=True)
    if "reading_direction" in data and data["reading_direction"] is not None:
        data["reading_direction"] = data["reading_direction"].value
    return db.update_series(series_id, **data)


@router.delete("/series/{series_id}")
def delete_series(request: Request, series_id: int):
    settings, db = _ctx(request)
    series = db.get_series(series_id)
    if not series:
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    db.delete_series(series_id)
    shutil.rmtree(settings.library_dir / f"series_{series_id}", ignore_errors=True)
    shutil.rmtree(settings.exports_dir / f"series_{series_id}", ignore_errors=True)
    cover = series.get("cover_path")
    if cover:
        Path(cover).unlink(missing_ok=True)
    return {"deleted": True, "series_id": series_id}


@router.get("/series/{series_id}/cover")
def get_series_cover(request: Request, series_id: int):
    _, db = _ctx(request)
    series = db.get_series(series_id)
    if not series or not series.get("cover_path"):
        raise HTTPException(status_code=404, detail="Capa não encontrada.")
    cover_file = Path(series["cover_path"])
    if not cover_file.exists():
        raise HTTPException(status_code=404, detail="Arquivo de capa ausente.")
    return FileResponse(cover_file, media_type="image/jpeg")


@router.get("/chapters/{chapter_id}/pages")
def list_chapter_pages(request: Request, chapter_id: int):
    _, db = _ctx(request)
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    images = list_sorted_images(Path(chap["folder_path"]))
    return {
        "chapter_id": chapter_id,
        "count": len(images),
        "pages": [
            {"index": i, "name": p.name, "url": f"/api/chapters/{chapter_id}/pages/{i}"}
            for i, p in enumerate(images)
        ],
    }


@router.get("/chapters/{chapter_id}/pages/inspect")
def inspect_chapter_pages_route(request: Request, chapter_id: int):
    _, db = _ctx(request)
    try:
        return inspect_chapter_pages(db, chapter_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/chapters/{chapter_id}/pages/reorder")
def reorder_chapter_pages_route(request: Request, chapter_id: int, payload: PageReorderRequest):
    _, db = _ctx(request)
    try:
        return reorder_chapter_pages(db, chapter_id, payload.order)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/chapters/{chapter_id}/pages/delete")
def delete_chapter_pages_route(request: Request, chapter_id: int, payload: PageDeleteRequest):
    _, db = _ctx(request)
    try:
        return delete_chapter_pages(db, chapter_id, payload.indices)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/chapters/{chapter_id}/pages/{page_index}/rotate")
def rotate_chapter_page_route(request: Request, chapter_id: int, page_index: int, payload: PageRotateRequest):
    _, db = _ctx(request)
    try:
        return rotate_chapter_page(db, chapter_id, page_index, degrees=payload.degrees)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/chapters/{chapter_id}/pages/{page_index}/panels", response_model=PagePanelsOut)
def get_page_panels(
    request: Request,
    chapter_id: int,
    page_index: int,
    direction: str = Query(default="rtl"),
):
    _, db = _ctx(request)
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    images = list_sorted_images(Path(chap["folder_path"]))
    if page_index < 0 or page_index >= len(images):
        raise HTTPException(status_code=404, detail="Página fora do intervalo.")
    w, h, boxes = detect_panels(images[page_index], direction=direction)
    return PagePanelsOut(
        chapter_id=chapter_id,
        page_index=page_index,
        width=w,
        height=h,
        direction=direction,
        panels=boxes,
    )


@router.get("/chapters/{chapter_id}/pages/{page_index}")
def get_chapter_page(request: Request, chapter_id: int, page_index: int):
    _, db = _ctx(request)
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    images = list_sorted_images(Path(chap["folder_path"]))
    if page_index < 0 or page_index >= len(images):
        raise HTTPException(status_code=404, detail="Página fora do intervalo.")
    return FileResponse(images[page_index])


@router.patch("/chapters/{chapter_id}", response_model=ChapterOut)
def update_chapter_route(request: Request, chapter_id: int, payload: ChapterUpdate):
    _, db = _ctx(request)
    updated = db.update_chapter(
        chapter_id,
        number=payload.number,
        title=payload.title,
        volume=payload.volume,
        clear_volume=payload.clear_volume,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    return updated


@router.delete("/chapters/{chapter_id}")
def delete_chapter(request: Request, chapter_id: int):
    _, db = _ctx(request)
    chap = db.delete_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    shutil.rmtree(Path(chap["folder_path"]), ignore_errors=True)
    return {"deleted": True, "chapter_id": chapter_id}


@router.post("/import/local/inspect")
def inspect_local_import_path(request: Request, payload: LocalImportRequest):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode inspecionar caminhos do disco.",
        )
    reject_unc(payload.path)
    _, db = _ctx(request)
    try:
        return inspect_local_path(
            db,
            payload.path,
            series_id=payload.series_id,
            series_title=payload.series_title,
            chapter_number=payload.chapter_number,
            volume=payload.volume,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/import/local")
def import_from_local_path(request: Request, payload: LocalImportRequest):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode importar caminhos do disco.",
        )
    reject_unc(payload.path)
    settings, db = _ctx(request)
    try:
        return import_local_path(
            settings,
            db,
            payload.path,
            series_id=payload.series_id,
            series_title=payload.series_title,
            chapter_number=payload.chapter_number,
            volume=payload.volume,
            language=payload.language,
            reading_direction=payload.reading_direction.value,
            selected_paths=payload.selected_paths,
            skip_duplicates=payload.skip_duplicates,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/import/local/async", status_code=202)
def enqueue_local_import(request: Request, payload: LocalImportRequest):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode importar caminhos do disco.",
        )
    reject_unc(payload.path)
    try:
        return request.app.state.jobs.submit_local_import(payload)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/import/upload")
async def import_uploaded_files(
    request: Request,
    files: list[UploadFile] = File(...),
    series_id: int | None = Form(default=None),
    series_title: str = Form(default=""),
    chapter_number: str = Form(default=""),
    chapter_title: str = Form(default=""),
    volume: str = Form(default=""),
    language: str = Form(default="pt-BR"),
    reading_direction: str = Form(default="rtl"),
):
    settings, db = _ctx(request)
    if not files:
        raise HTTPException(status_code=400, detail="Nenhum arquivo enviado.")

    archive_files: list[UploadFile] = []
    image_uploads: list[tuple[str, bytes]] = []

    for f in files:
        fname = f.filename or "file"
        suffix = Path(fname).suffix.lower()
        if suffix in ARCHIVE_EXTENSIONS:
            archive_files.append(f)
        elif is_image_file(fname):
            image_uploads.append((fname, await f.read()))

    imported_chapters: list[dict[str, Any]] = []
    series_by_id: dict[int, dict[str, Any]] = {}
    final_series: dict[str, Any] | None = None

    try:
        for idx, arch in enumerate(archive_files, start=1):
            orig_name = Path(arch.filename or "arch.cbz").name
            tmp_dir = Path(tempfile.mkdtemp(prefix=f"upload_{idx}_", dir=settings.tmp_dir))
            tmp_path = tmp_dir / orig_name
            with open(tmp_path, "wb") as out_f:
                while chunk := await arch.read(1024 * 1024):
                    out_f.write(chunk)
            try:
                ser, ch = import_archive_file(
                    settings,
                    db,
                    tmp_path,
                    series_id=series_id,
                    series_title=series_title or None,
                    chapter_number=(chapter_number if len(archive_files) == 1 and chapter_number else None),
                    chapter_title=chapter_title,
                    volume=volume or None,
                    source_name="upload",
                    language=language,
                    reading_direction=reading_direction,
                )
                final_series = ser
                series_by_id[int(ser["id"])] = ser
                imported_chapters.append(ch)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        if image_uploads:
            ser, ch = import_image_bytes_as_chapter(
                settings,
                db,
                images=image_uploads,
                series_id=series_id or (int(final_series["id"]) if final_series else None),
                series_title=series_title or "Série Importada",
                chapter_number=chapter_number or "1",
                chapter_title=chapter_title,
                volume=volume or None,
                source_name="upload",
                language=language,
                reading_direction=reading_direction,
            )
            final_series = ser
            series_by_id[int(ser["id"])] = ser
            imported_chapters.append(ch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not imported_chapters or not final_series:
        raise HTTPException(status_code=400, detail="Envie imagens (PNG/JPG/WebP) ou arquivos CBZ/ZIP/EPUB/PDF.")

    series_list = [db.get_series(sid) or s for sid, s in series_by_id.items()]
    return {
        "series": series_list[0] if series_list else final_series,
        "chapters": imported_chapters,
        "series_list": series_list,
        "series_count": len(series_list),
    }


@router.get("/metadata/anilist", response_model=list[MetadataCandidate])
async def search_metadata(q: str = Query(min_length=1)):
    try:
        return await search_anilist_manga(q)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao consultar AniList: {exc}") from exc


@router.post("/series/{series_id}/metadata/apply", response_model=SeriesOut)
async def apply_metadata(request: Request, series_id: int, payload: MetadataApplyRequest):
    settings, db = _ctx(request)
    try:
        return await apply_metadata_to_series(settings, db, series_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/series/{series_id}/health", response_model=SeriesHealthOut)
def get_series_health(request: Request, series_id: int):
    _, db = _ctx(request)
    try:
        return inspect_series_health(db, series_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/watch/info")
def get_watch_info(request: Request):
    settings, _ = _ctx(request)
    settings.watch_dir.mkdir(parents=True, exist_ok=True)
    status = request.app.state.auto_watcher.get_status()
    return {"watch_dir": status.effective_folder, "status": status.model_dump()}


@router.get("/watch/automation", response_model=WatchAutomationStatusOut)
def get_watch_automation(request: Request):
    return request.app.state.auto_watcher.get_status()


@router.put("/watch/automation", response_model=WatchAutomationStatusOut)
def update_watch_automation(request: Request, payload: WatchAutomationConfig):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode configurar a pasta vigiada.",
        )
    if payload.folder_path.strip():
        reject_unc(payload.folder_path)
    watcher = request.app.state.auto_watcher
    watcher.save_config(payload)
    return watcher.get_status()


@router.post("/watch/scan")
def run_watch_scan(
    request: Request,
    payload: WatchScanRequest | None = None,
    sync_convert: bool = Query(default=False),
):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode escanear pastas do computador.",
        )
    folder = payload.folder_path if payload else None
    if folder and folder.strip():
        reject_unc(folder)
    return request.app.state.auto_watcher.run_once(folder_override=folder, sync_convert=sync_convert)
