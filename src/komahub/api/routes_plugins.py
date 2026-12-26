from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from komahub.api.routes_bubbles import is_loopback
from komahub.models import (
    ConnectorChapterItem,
    ConnectorImportRequest,
    ConnectorSearchItem,
    GlobalMonitorSchedule,
    GlobalMonitorStatusOut,
    JobOut,
    PluginInstallRequest,
    PluginRepoCreate,
    PluginRepoOut,
    PluginSettingsUpdate,
    SeriesWatchCreate,
    SeriesWatchOut,
)
from komahub.services.monitor import check_all_watches, check_watch_updates, import_connector_chapters
from komahub.services.plugin_repos import (
    fetch_plugin_repo_catalog,
    install_plugin_from_repo,
    uninstall_plugin_file,
)

router = APIRouter(tags=["plugins"])


def _require_loopback(request: Request, detail: str) -> None:
    if not is_loopback(request):
        raise HTTPException(status_code=403, detail=detail)


@router.get("/api/plugins")
def list_plugins(request: Request):
    registry = request.app.state.registry
    settings = request.app.state.settings
    return {
        "plugins_dir": str(settings.plugins_dir),
        "connectors": [m.model_dump() for m in registry.list_manifests()],
        "errors": [e.model_dump() for e in registry.load_errors],
    }


@router.post("/api/plugins/reload")
def reload_plugins(request: Request):
    _require_loopback(request, "Acesso negado: apenas acesso local pode recarregar plugins.")
    registry = request.app.state.registry
    registry.reload()
    return {
        "reloaded": True,
        "connectors": [m.model_dump() for m in registry.list_manifests()],
        "errors": [e.model_dump() for e in registry.load_errors],
    }


@router.get("/api/plugins/{connector_id}/search", response_model=list[ConnectorSearchItem])
async def search_connector(
    request: Request,
    connector_id: str,
    q: str = Query(default=""),
    page: int = Query(default=1, ge=1),
):
    registry = request.app.state.registry
    conn = registry.get(connector_id)
    if not conn:
        raise HTTPException(status_code=404, detail=f"Conector '{connector_id}' não encontrado.")
    try:
        return await conn.search(q, page=page)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao buscar no conector '{connector_id}': {exc}") from exc


@router.get("/api/plugins/{connector_id}/chapters", response_model=list[ConnectorChapterItem])
async def list_connector_chapters(
    request: Request,
    connector_id: str,
    work_id: str = Query(min_length=1),
):
    registry = request.app.state.registry
    conn = registry.get(connector_id)
    if not conn:
        raise HTTPException(status_code=404, detail=f"Conector '{connector_id}' não encontrado.")
    try:
        return await conn.list_chapters(work_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao listar capítulos: {exc}") from exc


@router.post("/api/plugins/import")
async def import_from_connector(request: Request, payload: ConnectorImportRequest):
    settings = request.app.state.settings
    db = request.app.state.db
    registry = request.app.state.registry

    conn = registry.get(payload.connector_id)
    if not conn:
        raise HTTPException(status_code=404, detail=f"Conector '{payload.connector_id}' não encontrado.")
    try:
        return await import_connector_chapters(settings, db, conn, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---- Series Update Monitor ("Arr-lite" for Decoupled Plugins & OPDS) ----


@router.get("/api/watches", response_model=list[SeriesWatchOut])
def list_watches(request: Request, series_id: int | None = Query(default=None)):
    return request.app.state.db.list_series_watches(series_id=series_id)


@router.post("/api/watches", response_model=SeriesWatchOut, status_code=201)
def create_watch(request: Request, payload: SeriesWatchCreate):
    db = request.app.state.db
    if not db.get_series(payload.series_id):
        raise HTTPException(status_code=404, detail="Série não encontrada.")
    return db.create_series_watch(
        series_id=payload.series_id,
        source_type=payload.source_type,
        source_id=payload.source_id,
        work_id=payload.work_id,
        work_title=payload.work_title,
    )


@router.delete("/api/watches/{watch_id}")
def delete_watch(request: Request, watch_id: int):
    if not request.app.state.db.delete_series_watch(watch_id):
        raise HTTPException(status_code=404, detail="Monitor não encontrado.")
    return {"deleted": True, "watch_id": watch_id}


@router.post("/api/watches/{watch_id}/check", response_model=SeriesWatchOut)
async def check_single_watch(request: Request, watch_id: int):
    db = request.app.state.db
    registry = request.app.state.registry
    try:
        return await check_watch_updates(db, registry, watch_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao checar atualizações: {exc}") from exc


@router.post("/api/plugins/import/async", response_model=JobOut, status_code=202)
def enqueue_plugin_import(request: Request, payload: ConnectorImportRequest):
    registry = request.app.state.registry
    jobs = request.app.state.jobs
    try:
        return jobs.submit_plugin_import(registry, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/watches/check-all")
async def check_all_series_watches(request: Request):
    return await check_all_watches(request.app.state.db, request.app.state.registry)


@router.get("/api/watches/schedule", response_model=GlobalMonitorStatusOut)
def get_global_monitor_schedule(request: Request):
    return request.app.state.global_scheduler.get_status()


@router.put("/api/watches/schedule", response_model=GlobalMonitorStatusOut)
def update_global_monitor_schedule(request: Request, payload: GlobalMonitorSchedule):
    sched = request.app.state.global_scheduler
    sched.save_config(payload)
    return sched.get_status()


@router.post("/api/watches/schedule/run-now")
async def run_global_monitor_now(request: Request):
    return await request.app.state.global_scheduler.run_once()


# ---- Per-Plugin Settings (Auto-generated Web UI Form) ----


def _masked_plugin_values(conn) -> tuple[dict[str, Any], list[str]]:
    raw = conn.get_all_config()
    password_keys = {f.key for f in conn.manifest.config_schema if f.type == "password"}
    values: dict[str, Any] = {}
    configured_secrets: list[str] = []
    for key, val in raw.items():
        if key in password_keys:
            if str(val or ""):
                configured_secrets.append(key)
            values[key] = ""
        else:
            values[key] = val
    return values, configured_secrets


@router.get("/api/plugins/{connector_id}/settings")
def get_plugin_settings(request: Request, connector_id: str):
    _require_loopback(request, "Acesso negado: apenas acesso local pode consultar configurações de plugins.")
    registry = request.app.state.registry
    conn = registry.get(connector_id)
    if not conn:
        raise HTTPException(status_code=404, detail=f"Conector '{connector_id}' não encontrado.")
    values, configured_secrets = _masked_plugin_values(conn)
    return {
        "connector_id": connector_id,
        "name": conn.manifest.name,
        "schema": [f.to_model().model_dump() for f in conn.manifest.config_schema],
        "values": values,
        "configured_secrets": configured_secrets,
    }


@router.put("/api/plugins/{connector_id}/settings")
def update_plugin_settings(request: Request, connector_id: str, payload: PluginSettingsUpdate):
    _require_loopback(request, "Acesso negado: apenas acesso local pode alterar configurações de plugins.")
    registry = request.app.state.registry
    db = request.app.state.db
    conn = registry.get(connector_id)
    if not conn:
        raise HTTPException(status_code=404, detail=f"Conector '{connector_id}' não encontrado.")
    existing = db.get_plugin_settings(connector_id)
    password_keys = {f.key for f in conn.manifest.config_schema if f.type == "password"}
    merged = dict(payload.settings)
    for key in password_keys:
        if key in merged and merged[key] == "" and existing.get(key):
            merged[key] = existing[key]
    db.save_plugin_settings(connector_id, merged)
    values, configured_secrets = _masked_plugin_values(conn)
    return {
        "connector_id": connector_id,
        "values": values,
        "configured_secrets": configured_secrets,
        "saved": values,
    }


@router.delete("/api/plugins/installed/{source_file}")
def remove_installed_plugin(request: Request, source_file: str):
    _require_loopback(request, "Acesso negado: apenas acesso local pode remover plugins instalados.")
    settings = request.app.state.settings
    registry = request.app.state.registry
    try:
        return uninstall_plugin_file(settings, registry, source_file)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---- User-Managed External Plugin Repositories (index.json) ----


@router.get("/api/plugin-repos", response_model=list[PluginRepoOut])
def list_plugin_repos(request: Request):
    return request.app.state.db.list_plugin_repos()


@router.post("/api/plugin-repos", response_model=PluginRepoOut, status_code=201)
def add_plugin_repo(request: Request, payload: PluginRepoCreate):
    _require_loopback(request, "Acesso negado: apenas acesso local pode adicionar repositórios de plugins.")
    db = request.app.state.db
    try:
        return db.create_plugin_repo(payload.name, payload.url)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Já existe um repositório salvo com esta URL.") from exc


@router.delete("/api/plugin-repos/{repo_id}")
def remove_plugin_repo(request: Request, repo_id: int):
    _require_loopback(request, "Acesso negado: apenas acesso local pode remover repositórios de plugins.")
    if not request.app.state.db.delete_plugin_repo(repo_id):
        raise HTTPException(status_code=404, detail="Repositório não encontrado.")
    return {"deleted": True, "repo_id": repo_id}


@router.get("/api/plugin-repos/{repo_id}/catalog")
async def browse_plugin_repo(request: Request, repo_id: int):
    _require_loopback(request, "Acesso negado: apenas acesso local pode ler catálogos de repositórios de plugins.")
    db = request.app.state.db
    registry = request.app.state.registry
    repo = db.get_plugin_repo(repo_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repositório não encontrado.")
    try:
        return await fetch_plugin_repo_catalog(repo["url"], registry)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Falha ao ler index.json do repositório: {exc}") from exc


@router.post("/api/plugin-repos/install")
async def install_repo_plugin(request: Request, payload: PluginInstallRequest):
    _require_loopback(request, "Acesso negado: apenas acesso local pode instalar plugins.")
    settings = request.app.state.settings
    registry = request.app.state.registry
    try:
        return await install_plugin_from_repo(settings, registry, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao instalar plugin: {exc}") from exc
