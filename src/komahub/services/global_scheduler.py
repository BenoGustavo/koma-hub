from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone
from typing import Any

from komahub.connectors.registry import ConnectorRegistry
from komahub.db import Database
from komahub.models import (
    ConnectorChapterItem,
    ConnectorImportRequest,
    GlobalMonitorSchedule,
    GlobalMonitorStatusOut,
)
from komahub.services.jobs import JobManager
from komahub.services.monitor import check_all_watches

GLOBAL_SCHEDULE_KV = "global_monitor_schedule"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class GlobalMonitorScheduler:
    """
    Suwayomi-style Global Library Update scheduler: periodically checks all monitored series
    (across user plugins & OPDS catalogs) and optionally queues async imports for newly discovered chapters.
    """

    def __init__(self, db: Database, registry: ConnectorRegistry, jobs: JobManager) -> None:
        self.db = db
        self.registry = registry
        self.jobs = jobs
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_run_at: str | None = None
        self._last_new_count: int = 0
        self._last_error: str = ""

    def get_config(self) -> GlobalMonitorSchedule:
        raw = self.db.get_kv(GLOBAL_SCHEDULE_KV)
        if isinstance(raw, dict):
            try:
                return GlobalMonitorSchedule(**raw)
            except Exception:
                pass
        return GlobalMonitorSchedule()

    def save_config(self, cfg: GlobalMonitorSchedule) -> GlobalMonitorSchedule:
        self.db.set_kv(GLOBAL_SCHEDULE_KV, cfg.model_dump(mode="json"))
        self._wakeup_event.set()
        if cfg.enabled and not self.is_running:
            self.start()
        return cfg

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_status(self) -> GlobalMonitorStatusOut:
        cfg = self.get_config()
        with self._lock:
            return GlobalMonitorStatusOut(
                config=cfg,
                daemon_running=self.is_running and cfg.enabled,
                last_run_at=self._last_run_at,
                last_new_count=self._last_new_count,
                last_error=self._last_error,
            )

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="komahub-global-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wakeup_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = self.get_config()
            if cfg.enabled:
                try:
                    asyncio.run(self.run_once())
                except Exception:
                    pass
                wait_sec = max(300, cfg.interval_hours * 3600)
            else:
                wait_sec = 60
            self._wakeup_event.wait(timeout=wait_sec)
            self._wakeup_event.clear()

    async def run_once(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            return {
                "checked": 0,
                "total_new_chapters": 0,
                "watches": [],
                "queued_import_jobs": [],
                "already_running": True,
            }
        cfg = self.get_config()
        try:
            summary = await check_all_watches(self.db, self.registry)
            queued_jobs: list[str] = []

            if cfg.auto_import_new:
                for w in summary.get("watches") or []:
                    if w.get("source_type") != "plugin":
                        continue
                    new_chs = w.get("new_chapters") or []
                    if not new_chs:
                        continue
                    chapters_models = [ConnectorChapterItem(**c) for c in new_chs]
                    job = self.jobs.submit_plugin_import(
                        self.registry,
                        ConnectorImportRequest(
                            connector_id=w["source_id"],
                            work_id=w["work_id"],
                            work_title=w.get("series_title") or w.get("work_title") or "Série",
                            series_id=int(w["series_id"]),
                            chapters=chapters_models,
                        ),
                    )
                    queued_jobs.append(job.id)

            with self._lock:
                self._last_run_at = _utc_now()
                self._last_new_count = int(summary.get("total_new_chapters") or 0)
                self._last_error = ""

            summary["queued_import_jobs"] = queued_jobs
            return summary
        except Exception as exc:
            with self._lock:
                self._last_run_at = _utc_now()
                self._last_error = str(exc)
            raise
        finally:
            self._run_lock.release()
