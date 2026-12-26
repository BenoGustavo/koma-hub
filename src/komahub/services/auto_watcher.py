from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from komahub.config import Settings
from komahub.db import Database
from komahub.models import ConvertRequest, WatchAutomationConfig, WatchAutomationStatusOut
from komahub.services.converter import convert_and_export
from komahub.services.jobs import JobManager
from komahub.services.watcher import copy_exports_to_destination, scan_watch_folder

WATCH_KV_KEY = "watch_automation"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AutoWatchService:
    """
    Background Watch Folder daemon with post-import automation rules:
    Detect new files/folders (SHA-256 deduplicated) -> Import -> Optional Auto-Convert -> Optional Auto-Copy to USB/Sync Target.
    """

    def __init__(self, settings: Settings, db: Database, jobs: JobManager) -> None:
        self.settings = settings
        self.db = db
        self.jobs = jobs
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_run_at: str | None = None
        self._last_imported_count: int = 0
        self._total_auto_imported: int = 0
        self._last_error: str = ""

    def get_config(self) -> WatchAutomationConfig:
        raw = self.db.get_kv(WATCH_KV_KEY)
        if isinstance(raw, dict):
            try:
                return WatchAutomationConfig(**raw)
            except Exception:
                pass
        return WatchAutomationConfig()

    def save_config(self, cfg: WatchAutomationConfig) -> WatchAutomationConfig:
        self.db.set_kv(WATCH_KV_KEY, cfg.model_dump(mode="json"))
        self._wakeup_event.set()
        if cfg.enabled and not self.is_running:
            self.start()
        return cfg

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_status(self) -> WatchAutomationStatusOut:
        cfg = self.get_config()
        eff_folder = str(Path(cfg.folder_path).expanduser().resolve()) if cfg.folder_path.strip() else str(self.settings.watch_dir)
        with self._lock:
            return WatchAutomationStatusOut(
                config=cfg,
                effective_folder=eff_folder,
                daemon_running=self.is_running and cfg.enabled,
                last_run_at=self._last_run_at,
                last_imported_count=self._last_imported_count,
                total_auto_imported=self._total_auto_imported,
                last_error=self._last_error,
            )

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="komahub-auto-watch", daemon=True)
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
                self.run_once(sync_convert=False)
                wait_sec = max(5, cfg.interval_seconds)
            else:
                wait_sec = 30
            self._wakeup_event.wait(timeout=wait_sec)
            self._wakeup_event.clear()

    def run_once(self, folder_override: str | None = None, sync_convert: bool = False) -> dict[str, Any]:
        cfg = self.get_config()
        target_folder = folder_override or (cfg.folder_path.strip() or None)

        try:
            res = scan_watch_folder(self.settings, self.db, folder_path=target_folder)
            triggered_jobs: list[str] = []
            created_exports: list[int] = []
            copied_files: list[str] = []

            if cfg.auto_convert and res["imported"]:
                for item in res["imported"]:
                    cids = item.get("chapter_ids") or []
                    if not cids:
                        continue
                    conv_req = ConvertRequest(
                        series_id=int(item["series_id"]),
                        chapter_ids=[int(x) for x in cids],
                        output_format=cfg.output_format,
                        preset_id=cfg.preset_id,
                        generate_bubbles=cfg.generate_bubbles,
                        bubble_confidence=cfg.bubble_confidence,
                        include_free_text=cfg.include_free_text,
                    )
                    if sync_convert:
                        exp = convert_and_export(self.settings, self.db, conv_req)
                        part_ids = [int(i) for i in (exp.get("part_export_ids") or [exp["id"]])]
                        created_exports.extend(part_ids)
                        if cfg.auto_copy_target_id is not None:
                            tgt = self.db.get_export_target(cfg.auto_copy_target_id)
                            if tgt and Path(tgt["path"]).exists():
                                cp = copy_exports_to_destination(self.db, part_ids, Path(tgt["path"]))
                                copied_files.extend(f["destination"] for f in cp["files"])
                    else:
                        job = self.jobs.submit_convert(conv_req)
                        triggered_jobs.append(job.id)
                        if cfg.auto_copy_target_id is not None:
                            self._schedule_post_copy(job.id, cfg.auto_copy_target_id)

            with self._lock:
                self._last_run_at = _utc_now()
                self._last_imported_count = int(res["imported_count"])
                self._total_auto_imported += int(res["imported_count"])
                self._last_error = ""

            res["triggered_job_ids"] = triggered_jobs
            res["auto_export_ids"] = created_exports
            res["auto_copied_files"] = copied_files
            return res
        except Exception as exc:
            with self._lock:
                self._last_run_at = _utc_now()
                self._last_error = str(exc)
            raise

    def _schedule_post_copy(self, job_id: str, target_id: int) -> None:
        """Wait for a background conversion job to finish and copy its output to the configured USB/sync target."""
        def waiter() -> None:
            for _ in range(600):
                if self._stop_event.is_set():
                    return
                j = self.jobs.get_job(job_id)
                if not j or j.status == "failed":
                    return
                if j.status == "completed":
                    if j.result_export_ids:
                        tgt = self.db.get_export_target(target_id)
                        if tgt and Path(tgt["path"]).exists():
                            try:
                                copy_exports_to_destination(self.db, j.result_export_ids, Path(tgt["path"]))
                            except Exception:
                                pass
                    return
                self._stop_event.wait(timeout=0.5)

        threading.Thread(target=waiter, name=f"komahub-postcopy-{job_id}", daemon=True).start()
