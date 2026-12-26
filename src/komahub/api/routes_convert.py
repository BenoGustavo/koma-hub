from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from komahub.models import (
    BatchVolumeRequest,
    ConvertRequest,
    CustomPresetCreate,
    DevicePreset,
    ExportCopyRequest,
    ExportOut,
    ExportTargetCreate,
    ExportTargetOut,
    JobOut,
    PreviewPageRequest,
)
from komahub.api.routes_bubbles import is_loopback, reject_unc
from komahub.services.bubbles_core import sidecar_path_for_cbz
from komahub.services.converter import convert_and_export
from komahub.services.imaging import (
    PRESETS,
    get_preset,
    list_presets,
    list_sorted_images,
    preview_single_page,
)
from komahub.services.jobs import plan_batch_volumes
from komahub.services.opds_server import FORMAT_MIME
from komahub.services.watcher import copy_exports_to_destination

router = APIRouter(prefix="/api", tags=["converter"])


@router.get("/presets", response_model=list[DevicePreset])
def get_device_presets(request: Request):
    db = request.app.state.db
    return list_presets(db=db)


@router.post("/presets/custom", response_model=DevicePreset, status_code=201)
def create_custom_preset(request: Request, payload: CustomPresetCreate):
    db = request.app.state.db
    slug = re.sub(r"[^a-z0-9]+", "_", payload.name.lower()).strip("_") or "custom"
    preset_id = f"custom_{slug}"
    if preset_id in PRESETS:
        preset_id = f"{preset_id}_user"
    cfg = payload.model_dump(mode="json")
    saved = db.save_custom_preset(preset_id, payload.name, cfg)
    return DevicePreset(**saved)


@router.delete("/presets/custom/{preset_id}")
def delete_custom_preset(request: Request, preset_id: str):
    db = request.app.state.db
    if preset_id in PRESETS:
        raise HTTPException(status_code=400, detail="Não é possível remover presets integrados.")
    if not db.delete_custom_preset(preset_id):
        raise HTTPException(status_code=404, detail="Preset customizado não encontrado.")
    return {"deleted": True, "preset_id": preset_id}


@router.post("/convert/preview")
def preview_conversion_page(request: Request, payload: PreviewPageRequest):
    db = request.app.state.db
    chap = db.get_chapter(payload.chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    images = list_sorted_images(Path(chap["folder_path"]))
    if not images:
        raise HTTPException(status_code=400, detail="Capítulo sem páginas.")
    idx = min(payload.page_index, len(images) - 1)
    try:
        preset = get_preset(payload.preset_id, db=db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    result = preview_single_page(
        images[idx],
        auto_crop=preset.auto_crop if payload.auto_crop is None else payload.auto_crop,
        crop_black_borders=preset.crop_black_borders if payload.crop_black_borders is None else payload.crop_black_borders,
        crop_threshold=preset.crop_threshold,
        spread_mode=preset.spread_mode if payload.spread_mode is None else payload.spread_mode,
        slice_webtoon=preset.slice_webtoon if payload.slice_webtoon is None else payload.slice_webtoon,
        panel_split=preset.panel_split if payload.panel_split is None else payload.panel_split,
        grayscale=preset.grayscale if payload.grayscale is None else payload.grayscale,
        preserve_color_pages=(
            preset.preserve_color_pages if payload.preserve_color_pages is None else payload.preserve_color_pages
        ),
        eink_4bit=preset.eink_4bit if payload.eink_4bit is None else payload.eink_4bit,
        dither=preset.dither if payload.dither is None else payload.dither,
        auto_levels=preset.auto_levels if payload.auto_levels is None else payload.auto_levels,
        anti_moire=preset.anti_moire if payload.anti_moire is None else payload.anti_moire,
        contrast=preset.contrast if payload.contrast is None else payload.contrast,
        gamma=preset.gamma if payload.gamma is None else payload.gamma,
        max_width=preset.target_width if payload.max_width is None else payload.max_width,
        max_height=preset.target_height if payload.max_height is None else payload.max_height,
        image_encoding=preset.image_encoding if payload.image_encoding is None else payload.image_encoding,
        quality=preset.quality if payload.quality is None else payload.quality,
    )
    result["page_index"] = idx
    result["chapter_page_count"] = len(images)
    result["file_name"] = images[idx].name
    return result


@router.post("/convert", response_model=ExportOut, status_code=201)
def run_conversion(request: Request, payload: ConvertRequest):
    settings = request.app.state.settings
    db = request.app.state.db
    try:
        return convert_and_export(settings, db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/convert/async", response_model=JobOut, status_code=202)
def enqueue_conversion(request: Request, payload: ConvertRequest):
    jobs = request.app.state.jobs
    try:
        return jobs.submit_convert(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/convert/batch-plan")
def preview_batch_volumes(request: Request, payload: BatchVolumeRequest):
    db = request.app.state.db
    try:
        plan = plan_batch_volumes(db, payload)
        return {"volume_count": len(plan), "volumes": plan}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/convert/batch", response_model=JobOut, status_code=202)
def enqueue_batch_volumes(request: Request, payload: BatchVolumeRequest):
    jobs = request.app.state.jobs
    try:
        return jobs.submit_batch_volumes(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(request: Request):
    return request.app.state.jobs.list_jobs()


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(request: Request, job_id: str):
    job = request.app.state.jobs.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return job


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(request: Request, job_id: str):
    job = request.app.state.jobs.cancel_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return job


@router.get("/exports", response_model=list[ExportOut])
def list_exports(request: Request, series_id: int | None = Query(default=None)):
    db = request.app.state.db
    return db.list_exports(series_id=series_id)


@router.get("/exports/{export_id}/download")
def download_export(request: Request, export_id: int):
    db = request.app.state.db
    exp = db.get_export(export_id)
    if not exp:
        raise HTTPException(status_code=404, detail="Exportação não encontrada.")
    file_path = Path(exp["file_path"])
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Arquivo exportado não encontrado no disco.")
    media_type = FORMAT_MIME.get(exp["format"], "application/octet-stream")
    return FileResponse(file_path, media_type=media_type, filename=file_path.name)


@router.delete("/exports/{export_id}")
def delete_export(request: Request, export_id: int):
    db = request.app.state.db
    exp = db.delete_export(export_id)
    if not exp:
        raise HTTPException(status_code=404, detail="Exportação não encontrada.")
    exp_path = Path(exp["file_path"])
    exp_path.unlink(missing_ok=True)
    sidecar_path_for_cbz(exp_path).unlink(missing_ok=True)
    return {"deleted": True, "export_id": export_id}


# ---- USB / Local Sync Export Targets ----


@router.get("/targets", response_model=list[ExportTargetOut])
def list_export_targets(request: Request):
    return request.app.state.db.list_export_targets()


@router.post("/targets", response_model=ExportTargetOut, status_code=201)
def create_export_target(request: Request, payload: ExportTargetCreate):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode cadastrar destinos.",
        )
    raw_path = reject_unc(payload.path)
    try:
        dest = Path(raw_path).expanduser().resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail="Caminho de destino inválido.") from exc
    if dest == dest.parent:
        raise HTTPException(
            status_code=400,
            detail="Não é permitido cadastrar a raiz do disco como destino.",
        )
    db = request.app.state.db
    try:
        return db.create_export_target(payload.name, raw_path)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Este destino já está salvo.") from exc


@router.delete("/targets/{target_id}")
def delete_export_target(request: Request, target_id: int):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode remover destinos.",
        )
    if not request.app.state.db.delete_export_target(target_id):
        raise HTTPException(status_code=404, detail="Destino não encontrado.")
    return {"deleted": True, "target_id": target_id}


@router.post("/exports/copy")
def copy_exports(request: Request, payload: ExportCopyRequest):
    if not is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado: apenas acesso local pode copiar arquivos para pastas do computador.",
        )
    db = request.app.state.db
    dest_path = payload.destination_path
    if payload.target_id is not None:
        target = db.get_export_target(payload.target_id)
        if not target:
            raise HTTPException(status_code=404, detail="Destino salvo não encontrado.")
        dest_path = target["path"]
    if not dest_path:
        raise HTTPException(status_code=400, detail="Informe um destino salvo ou um caminho de pasta.")
    reject_unc(dest_path)
    try:
        return copy_exports_to_destination(db, payload.export_ids, Path(dest_path))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
