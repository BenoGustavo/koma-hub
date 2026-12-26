from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from komahub import __version__
from komahub.api.routes_bubbles import router as bubbles_router
from komahub.api.routes_collections import router as collections_router
from komahub.api.routes_convert import router as convert_router
from komahub.api.routes_kosync import router as kosync_router
from komahub.api.routes_library import router as library_router
from komahub.api.routes_opds import router as opds_router
from komahub.api.routes_plugins import router as plugins_router
from komahub.config import Settings
from komahub.connectors.registry import ConnectorRegistry
from komahub.db import Database
from komahub.services.auto_watcher import AutoWatchService
from komahub.services.global_scheduler import GlobalMonitorScheduler
from komahub.services.jobs import JobManager

WEB_DIR = Path(__file__).resolve().parent / "web"


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    cfg.ensure_directories()

    db = Database(cfg.db_path)
    registry = ConnectorRegistry(cfg, db=db)
    jobs = JobManager(cfg, db)
    auto_watcher = AutoWatchService(cfg, db, jobs)
    global_scheduler = GlobalMonitorScheduler(db, registry, jobs)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_watcher.get_config().enabled:
            auto_watcher.start()
        if global_scheduler.get_config().enabled:
            global_scheduler.start()
        try:
            yield
        finally:
            global_scheduler.stop()
            auto_watcher.stop()
            jobs.shutdown()

    app = FastAPI(
        title="KomaHub",
        version=__version__,
        description="Plataforma tudo-em-um de mangás e quadrinhos: Múltiplas Bibliotecas, Categorias, Listas de Leitura, Multi-Perfil, Estúdio E-Ink Pro, Leitor Web Pro, OPDS-PSE, KOReader Sync e Plataforma de Plugins.",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.db = db
    app.state.registry = registry
    app.state.jobs = jobs
    app.state.auto_watcher = auto_watcher
    app.state.global_scheduler = global_scheduler

    app.include_router(library_router)
    app.include_router(bubbles_router)
    app.include_router(collections_router)
    app.include_router(convert_router)
    app.include_router(opds_router)
    app.include_router(plugins_router)
    app.include_router(kosync_router)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
