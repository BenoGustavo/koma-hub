from __future__ import annotations

import asyncio
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from komahub.config import Settings
from komahub.connectors.registry import ConnectorRegistry
from komahub.db import Database
from komahub.models import (
    BatchVolumeRequest,
    BubbleScanRequest,
    ConnectorImportRequest,
    ConvertRequest,
    JobOut,
    LocalImportRequest,
)
from komahub.services.bubbles import (
    BubbleDetectorBackend,
    ScanCancelledError,
    download_bubble_models,
    get_default_backend,
    scan_cbz_path,
    scan_chapter_bubbles,
)
from komahub.services.converter import convert_and_export
from komahub.services.imaging import make_cover_thumbnail
from komahub.services.importer import (
    ImportCancelledError,
    import_archive_file,
    import_image_bytes_as_chapter,
    import_local_path,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobCancelledError(Exception):
    pass


def plan_batch_volumes(db: Database, req: BatchVolumeRequest) -> list[dict[str, Any]]:
    """Compute volume groupings before converting so users can preview volume splits."""
    series = db.get_series(req.series_id)
    if not series:
        raise ValueError(f"Série {req.series_id} não encontrada.")

    chapters = db.list_chapters(req.series_id)
    if not chapters:
        raise ValueError("Esta série não possui capítulos para agrupar em volumes.")

    groups: list[tuple[str, list[dict[str, Any]]]] = []

    if req.use_existing_volume_field and any(c.get("volume") for c in chapters):
        by_vol: dict[str, list[dict[str, Any]]] = {}
        order: list[str] = []
        for c in chapters:
            vlabel = str(c.get("volume") or "Extras").strip()
            if vlabel not in by_vol:
                by_vol[vlabel] = []
                order.append(vlabel)
            by_vol[vlabel].append(c)
        for vlabel in order:
            groups.append((vlabel, by_vol[vlabel]))
    else:
        n = max(1, req.chapters_per_volume)
        vol_num = req.start_volume
        for i in range(0, len(chapters), n):
            chunk = chapters[i : i + n]
            groups.append((f"{vol_num:02d}", chunk))
            vol_num += 1

    plan: list[dict[str, Any]] = []
    for vol_label, ch_list in groups:
        first_num = ch_list[0]["number"]
        last_num = ch_list[-1]["number"]
        ch_range = f"Cap. {first_num}" if first_num == last_num else f"Caps. {first_num}–{last_num}"
        plan.append(
            {
                "volume": vol_label,
                "title": f"{series['title']} - Vol. {vol_label}",
                "chapter_range": ch_range,
                "chapter_ids": [int(c["id"]) for c in ch_list],
                "chapter_count": len(ch_list),
                "page_count": sum(int(c.get("page_count") or 0) for c in ch_list),
                "size_bytes": sum(int(c.get("size_bytes") or 0) for c in ch_list),
            }
        )
    return plan


class JobManager:
    """Unified thread-backed async queue for conversions, batch volumes, and plugin downloads (with cancel & retry)."""

    def __init__(self, settings: Settings, db: Database, max_workers: int = 2) -> None:
        self.settings = settings
        self.db = db
        self._lock = threading.Lock()
        self._jobs: dict[str, JobOut] = {}
        self._cancel_flags: dict[str, threading.Event] = {}
        self._order: list[str] = []
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="komahub-job")

    def shutdown(self) -> None:
        with self._lock:
            for ev in self._cancel_flags.values():
                ev.set()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _create_job(self, kind: str, title: str, total_steps: int = 1) -> tuple[JobOut, threading.Event]:
        now = _utc_now()
        job = JobOut(
            id=uuid.uuid4().hex[:12],
            kind=kind,
            title=title,
            status="queued",
            progress=0.0,
            current_step=0,
            total_steps=max(1, total_steps),
            message="Na fila...",
            created_at=now,
            updated_at=now,
        )
        cancel_ev = threading.Event()
        with self._lock:
            self._jobs[job.id] = job
            self._cancel_flags[job.id] = cancel_ev
            self._order.insert(0, job.id)
            if len(self._order) > 100:
                drop_id = self._order.pop()
                self._jobs.pop(drop_id, None)
                self._cancel_flags.pop(drop_id, None)
        return job, cancel_ev

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            data = job.model_dump()
            data.update(fields)
            data["updated_at"] = _utc_now()
            self._jobs[job_id] = JobOut(**data)

    def cancel_job(self, job_id: str) -> JobOut | None:
        with self._lock:
            ev = self._cancel_flags.get(job_id)
            job = self._jobs.get(job_id)
            if not job:
                return None
            if ev:
                ev.set()
            if job.status in ("queued", "running"):
                data = job.model_dump()
                data["status"] = "cancelled"
                data["message"] = "Cancelado pelo usuário."
                data["updated_at"] = _utc_now()
                self._jobs[job_id] = JobOut(**data)
            return self._jobs[job_id]

    def get_job(self, job_id: str) -> JobOut | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self) -> list[JobOut]:
        with self._lock:
            return [self._jobs[jid] for jid in self._order if jid in self._jobs]

    def submit_convert(
        self,
        req: ConvertRequest,
        on_complete: Callable[[JobOut], None] | None = None,
    ) -> JobOut:
        series = self.db.get_series(req.series_id)
        if not series:
            raise ValueError(f"Série {req.series_id} não encontrada.")
        label = req.export_title or (f"{series['title']} - Vol. {req.volume}" if req.volume else series["title"])
        job, cancel_ev = self._create_job("convert", f"Converter {label} ({req.output_format.value.upper()})", total_steps=100)

        def runner() -> None:
            if cancel_ev.is_set():
                return
            self._update_job(job.id, status="running", message="Iniciando processamento...")
            try:
                def on_progress(done: int, total: int, msg: str) -> None:
                    if cancel_ev.is_set():
                        raise JobCancelledError()
                    pct = round((done / max(1, total)) * 96.0, 1)
                    self._update_job(job.id, current_step=done, total_steps=total, progress=pct, message=msg)

                exp = convert_and_export(self.settings, self.db, req, progress_cb=on_progress)
                part_ids = exp.get("part_export_ids") or [int(exp["id"])]
                part_note = f" ({len(part_ids)} partes auto-divididas)" if len(part_ids) > 1 else ""
                self._update_job(
                    job.id,
                    status="completed",
                    progress=100.0,
                    message=f"Concluído: {exp['file_name']}{part_note} ({exp['savings_percent']:+.1f}% economia)",
                    result_export_ids=[int(i) for i in part_ids],
                )
                if on_complete is not None:
                    finished = self.get_job(job.id)
                    if finished is not None:
                        try:
                            on_complete(finished)
                        except Exception:
                            pass
            except JobCancelledError:
                self._update_job(job.id, status="cancelled", message="Cancelado pelo usuário.")
            except Exception as exc:
                self._update_job(job.id, status="failed", error=str(exc), message=f"Falha: {exc}")

        self._executor.submit(runner)
        return job

    def submit_batch_volumes(self, req: BatchVolumeRequest) -> JobOut:
        plan = plan_batch_volumes(self.db, req)
        series = self.db.get_series(req.series_id)
        title = series["title"] if series else f"Série {req.series_id}"
        total_pages = max(1, sum(item["page_count"] for item in plan))
        job, cancel_ev = self._create_job(
            "batch_volumes",
            f"Gerar {len(plan)} volume(s) de {title} ({req.output_format.value.upper()})",
            total_steps=total_pages,
        )

        def runner() -> None:
            if cancel_ev.is_set():
                return
            self._update_job(job.id, status="running", message=f"Preparando {len(plan)} volume(s)...")
            export_ids: list[int] = []
            pages_done_before = 0
            try:
                for v_idx, vol_spec in enumerate(plan, start=1):
                    if cancel_ev.is_set():
                        raise JobCancelledError()
                    conv_req = ConvertRequest(
                        series_id=req.series_id,
                        chapter_ids=vol_spec["chapter_ids"],
                        output_format=req.output_format,
                        preset_id=req.preset_id,
                        export_title=vol_spec["title"],
                        volume=vol_spec["volume"],
                        auto_crop=req.auto_crop,
                        crop_black_borders=req.crop_black_borders,
                        grayscale=req.grayscale,
                        preserve_color_pages=req.preserve_color_pages,
                        eink_4bit=req.eink_4bit,
                        dither=req.dither,
                        auto_levels=req.auto_levels,
                        anti_moire=req.anti_moire,
                        contrast=req.contrast,
                        gamma=req.gamma,
                        spread_mode=req.spread_mode,
                        remove_blank_pages=req.remove_blank_pages,
                        slice_webtoon=req.slice_webtoon,
                        panel_split=req.panel_split,
                        reading_direction=req.reading_direction,
                        image_encoding=req.image_encoding,
                        quality=req.quality,
                        max_width=req.max_width,
                        max_height=req.max_height,
                        max_size_mb=req.max_size_mb,
                        include_comic_info=req.include_comic_info,
                        generate_bubbles=req.generate_bubbles,
                        bubble_confidence=req.bubble_confidence,
                        include_free_text=req.include_free_text,
                    )

                    def on_progress(done: int, total: int, msg: str, _v=v_idx, _base=pages_done_before) -> None:
                        if cancel_ev.is_set():
                            raise JobCancelledError()
                        overall_done = _base + done
                        pct = round(min(99.0, (overall_done / total_pages) * 100.0), 1)
                        self._update_job(
                            job.id,
                            current_step=overall_done,
                            total_steps=total_pages,
                            progress=pct,
                            message=f"[Vol {_v}/{len(plan)}] {msg}",
                            result_export_ids=list(export_ids),
                        )

                    exp = convert_and_export(self.settings, self.db, conv_req, progress_cb=on_progress)
                    part_ids = exp.get("part_export_ids") or [int(exp["id"])]
                    export_ids.extend(int(i) for i in part_ids)
                    pages_done_before += vol_spec["page_count"]

                self._update_job(
                    job.id,
                    status="completed",
                    current_step=total_pages,
                    progress=100.0,
                    message=f"{len(export_ids)} volume(s) gerados com sucesso!",
                    result_export_ids=export_ids,
                )
            except JobCancelledError:
                self._update_job(job.id, status="cancelled", message="Cancelado pelo usuário.", result_export_ids=export_ids)
            except Exception as exc:
                self._update_job(
                    job.id,
                    status="failed",
                    error=str(exc),
                    message=f"Falha no lote: {exc}",
                    result_export_ids=export_ids,
                )

        self._executor.submit(runner)
        return job

    def submit_plugin_import(self, registry: ConnectorRegistry, payload: ConnectorImportRequest) -> JobOut:
        """Enqueue a non-blocking plugin/connector download job with per-chapter progress, cancel & 2x retry."""
        conn = registry.get(payload.connector_id)
        if not conn:
            raise ValueError(f"Conector '{payload.connector_id}' não encontrado.")
        total_ch = len(payload.chapters)
        job, cancel_ev = self._create_job(
            "plugin_import",
            f"Importar {total_ch} cap(s) de {payload.work_title} ({conn.manifest.name})",
            total_steps=total_ch,
        )

        async def _run_async() -> None:
            if cancel_ev.is_set():
                return
            self._update_job(job.id, status="running", message=f"Iniciando download de {total_ch} capítulo(s)...")
            final_series: dict[str, Any] | None = None
            imported_count = 0
            source_label = f"plugin:{conn.manifest.id}"

            async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                for idx, ch_item in enumerate(payload.chapters, start=1):
                    if cancel_ev.is_set():
                        raise JobCancelledError()
                    self._update_job(
                        job.id,
                        current_step=idx - 1,
                        total_steps=total_ch,
                        progress=round(((idx - 1) / max(1, total_ch)) * 96.0, 1),
                        message=f"Baixando Cap. {ch_item.number} ({idx}/{total_ch})...",
                    )
                    # Up to 2 automatic retries on transient HTTP/network errors
                    last_exc: Exception | None = None
                    dl = None
                    for attempt in range(3):
                        try:
                            dl = await conn.fetch_chapter(payload.work_id, ch_item.chapter_id)
                            last_exc = None
                            break
                        except Exception as exc:
                            last_exc = exc
                            if attempt < 2:
                                await asyncio.sleep(0.5 * (attempt + 1))
                    if last_exc is not None or dl is None:
                        raise last_exc or RuntimeError(f"Falha ao obter capítulo {ch_item.number}")

                    target_series_id = payload.series_id or (int(final_series["id"]) if final_series else None)
                    if dl.archive_bytes or dl.archive_url:
                        raw_bytes = dl.archive_bytes
                        if raw_bytes is None and dl.archive_url:
                            r = await client.get(dl.archive_url, headers=dl.archive_headers)
                            r.raise_for_status()
                            raw_bytes = r.content
                        suffix = Path(dl.archive_filename).suffix.lower() or ".cbz"
                        tmp_arch = self.settings.tmp_dir / f"job_{job.id}_{idx}{suffix}"
                        tmp_arch.write_bytes(raw_bytes or b"")
                        try:
                            ser, _ = import_archive_file(
                                self.settings,
                                self.db,
                                tmp_arch,
                                series_id=target_series_id,
                                series_title=payload.work_title,
                                chapter_number=ch_item.number,
                                chapter_title=ch_item.title,
                                volume=ch_item.volume,
                                source_name=source_label,
                                language=payload.language,
                            )
                        finally:
                            tmp_arch.unlink(missing_ok=True)
                    elif dl.pages:
                        images_payload: list[tuple[str, bytes]] = []
                        for page in dl.pages:
                            if cancel_ev.is_set():
                                raise JobCancelledError()
                            if page.data is not None:
                                images_payload.append((page.filename, page.data))
                            elif page.local_path is not None and page.local_path.exists():
                                images_payload.append((page.filename, page.local_path.read_bytes()))
                            elif page.url:
                                r = await client.get(page.url, headers=page.headers)
                                r.raise_for_status()
                                images_payload.append((page.filename, r.content))
                        ser, _ = import_image_bytes_as_chapter(
                            self.settings,
                            self.db,
                            images=images_payload,
                            series_id=target_series_id,
                            series_title=payload.work_title,
                            chapter_number=ch_item.number,
                            chapter_title=ch_item.title,
                            volume=ch_item.volume,
                            source_name=source_label,
                            author=payload.author,
                            description=payload.description,
                            language=payload.language,
                        )
                    else:
                        raise ValueError(f"Conector não retornou conteúdo para Cap. {ch_item.number}.")

                    final_series = ser
                    imported_count += 1

                if final_series:
                    updates: dict[str, Any] = {}
                    if payload.author and not final_series.get("author"):
                        updates["author"] = payload.author
                    if payload.description and not final_series.get("description"):
                        updates["description"] = payload.description
                    if payload.cover_url and not final_series.get("has_cover"):
                        try:
                            r = await client.get(payload.cover_url)
                            if r.status_code == 200:
                                tmp_c = self.settings.tmp_dir / f"job_cover_{final_series['id']}.img"
                                tmp_c.write_bytes(r.content)
                                dest = self.settings.covers_dir / f"series_{final_series['id']}.jpg"
                                make_cover_thumbnail(tmp_c, dest)
                                tmp_c.unlink(missing_ok=True)
                                updates["cover_path"] = str(dest)
                        except Exception:
                            pass
                    if updates:
                        self.db.update_series(int(final_series["id"]), **updates)

            self._update_job(
                job.id,
                status="completed",
                current_step=total_ch,
                total_steps=total_ch,
                progress=100.0,
                message=f"Importados {imported_count} capítulo(s) em \"{payload.work_title}\"!",
            )

        def runner() -> None:
            try:
                asyncio.run(_run_async())
            except JobCancelledError:
                self._update_job(job.id, status="cancelled", message="Importação cancelada pelo usuário.")
            except Exception as exc:
                self._update_job(job.id, status="failed", error=str(exc), message=f"Falha na importação: {exc}")

        self._executor.submit(runner)
        return job

    def submit_bubble_model_download(self) -> JobOut:
        """Enqueue local download of RT-DETR-v2 bubble and YOLO panel detector weights."""
        job, cancel_ev = self._create_job(
            "bubble_model_download",
            "Baixar modelos de detecção de balões",
            total_steps=2,
        )

        def runner() -> None:
            if cancel_ev.is_set():
                return
            self._update_job(job.id, status="running", message="Iniciando download dos modelos...")
            try:
                def on_progress(done: int, total: int, msg: str) -> None:
                    if cancel_ev.is_set():
                        raise JobCancelledError()
                    pct = round((done / max(1, total)) * 100.0, 1)
                    self._update_job(job.id, current_step=done, total_steps=total, progress=pct, message=msg)

                download_bubble_models(self.settings, progress_cb=on_progress)
                if cancel_ev.is_set():
                    raise JobCancelledError()
                self._update_job(
                    job.id,
                    status="completed",
                    current_step=2,
                    total_steps=2,
                    progress=100.0,
                    message="Modelos de detecção prontos.",
                )
            except JobCancelledError:
                self._update_job(job.id, status="cancelled", message="Cancelado pelo usuário.")
            except Exception as exc:
                self._update_job(job.id, status="failed", error=str(exc), message=f"Falha: {exc}")

        self._executor.submit(runner)
        return job

    def submit_bubble_scan_chapter(
        self,
        chapter_id: int,
        req: BubbleScanRequest,
        backend: BubbleDetectorBackend | None = None,
    ) -> JobOut:
        """Enqueue bubble detection for one library chapter."""
        chapter = self.db.get_chapter(chapter_id)
        if not chapter:
            raise ValueError(f"Capítulo {chapter_id} não encontrado.")
        scan_mode = req.scan_mode or "rescan_unedited"
        total_pages = max(1, int(chapter.get("page_count") or 1))
        job, cancel_ev = self._create_job(
            "bubble_scan",
            f"Detectar balões - Cap. {chapter['number']}",
            total_steps=total_pages,
        )

        def runner() -> None:
            if cancel_ev.is_set():
                return
            self._update_job(job.id, status="running", message="Iniciando detecção de balões...")
            try:
                def on_progress(done: int, total: int, msg: str) -> None:
                    if cancel_ev.is_set():
                        raise JobCancelledError()
                    pct = round((done / max(1, total)) * 96.0, 1)
                    self._update_job(job.id, current_step=done, total_steps=total, progress=pct, message=msg)

                active_backend = backend if backend is not None else get_default_backend(self.settings)
                res = scan_chapter_bubbles(
                    Path(chapter["folder_path"]),
                    backend=active_backend,
                    direction=req.direction,
                    conf_threshold=req.confidence,
                    include_free_text=req.include_free_text,
                    scan_mode=scan_mode,
                    progress_cb=on_progress,
                    cancel_cb=cancel_ev.is_set,
                )
                msg = (
                    "Mapa existente preservado (pulado)."
                    if res["skipped"]
                    else f"Concluído: {res['scanned_pages']}/{res['source_pages']} página(s) analisadas."
                )
                if cancel_ev.is_set():
                    raise JobCancelledError()
                self._update_job(
                    job.id,
                    status="completed",
                    current_step=total_pages,
                    total_steps=total_pages,
                    progress=100.0,
                    message=msg,
                )
            except (JobCancelledError, ScanCancelledError):
                self._update_job(job.id, status="cancelled", message="Cancelado pelo usuário.")
            except Exception as exc:
                self._update_job(job.id, status="failed", error=str(exc), message=f"Falha: {exc}")

        self._executor.submit(runner)
        return job

    def submit_bubble_scan_cbz(
        self,
        target_path: Path,
        req: BubbleScanRequest,
        backend: BubbleDetectorBackend | None = None,
    ) -> JobOut:
        """Enqueue bubble detection for a CBZ file or directory of CBZ files."""
        target = Path(target_path)
        if not target.exists():
            raise ValueError(f"Caminho não encontrado: {target}")
        job, cancel_ev = self._create_job(
            "bubble_scan",
            f"Detectar balões - {target.name}",
            total_steps=100,
        )

        def runner() -> None:
            if cancel_ev.is_set():
                return
            self._update_job(job.id, status="running", message="Iniciando varredura CBZ...")
            try:
                def on_progress(done: int, total: int, msg: str) -> None:
                    if cancel_ev.is_set():
                        raise JobCancelledError()
                    pct = round((done / max(1, total)) * 96.0, 1)
                    self._update_job(job.id, current_step=done, total_steps=total, progress=pct, message=msg)

                active_backend = backend if backend is not None else get_default_backend(self.settings)
                res = scan_cbz_path(
                    target,
                    backend=active_backend,
                    direction=req.direction,
                    conf_threshold=req.confidence,
                    include_free_text=req.include_free_text,
                    scan_mode=req.scan_mode,
                    progress_cb=on_progress,
                    cancel_cb=cancel_ev.is_set,
                )
                if cancel_ev.is_set():
                    raise JobCancelledError()
                self._update_job(
                    job.id,
                    status="completed",
                    current_step=100,
                    total_steps=100,
                    progress=100.0,
                    message=(
                        f"Concluído: {res['scanned_files']} analisado(s), "
                        f"{res['skipped_files']} pulado(s)."
                    ),
                )
            except (JobCancelledError, ScanCancelledError):
                self._update_job(job.id, status="cancelled", message="Cancelado pelo usuário.")
            except Exception as exc:
                self._update_job(job.id, status="failed", error=str(exc), message=f"Falha: {exc}")

        self._executor.submit(runner)
        return job

    def submit_local_import(self, req: LocalImportRequest) -> JobOut:
        """Enqueue a local disk import with live byte-weighted progress, dedup, and cancellation."""
        target = Path(req.path).expanduser().resolve()
        if not target.exists():
            raise FileNotFoundError(f"Caminho não encontrado: {target}")
        job, cancel_ev = self._create_job(
            "local_import",
            f"Importar - {target.name}",
            total_steps=100,
        )

        def runner() -> None:
            if cancel_ev.is_set():
                return
            self._update_job(job.id, status="running", progress=1.0, message=f"Analisando {target.name}...")
            try:
                def on_progress(done: int, total: int, msg: str) -> None:
                    if cancel_ev.is_set():
                        raise JobCancelledError()
                    pct = round(max(1.0, min(98.0, (done / max(1, total)) * 98.0)), 1)
                    self._update_job(job.id, current_step=done, total_steps=total, progress=pct, message=msg)

                res = import_local_path(
                    self.settings,
                    self.db,
                    req.path,
                    series_id=req.series_id,
                    series_title=req.series_title,
                    chapter_number=req.chapter_number,
                    volume=req.volume,
                    language=req.language,
                    reading_direction=req.reading_direction.value,
                    selected_paths=req.selected_paths,
                    skip_duplicates=req.skip_duplicates,
                    progress_cb=on_progress,
                    cancel_cb=cancel_ev.is_set,
                )
                if cancel_ev.is_set():
                    raise JobCancelledError()
                ser = res.get("series")
                chaps = res.get("chapters") or []
                series_list = res.get("series_list") or ([ser] if ser else [])
                series_count = int(res.get("series_count") or len(series_list))
                skipped_count = int(res.get("skipped_count") or 0)
                errors = res.get("errors") or []

                skip_note = f" ({skipped_count} já na biblioteca)" if skipped_count > 0 else ""
                err_note = f" • {len(errors)} erro(s)" if errors else ""
                if len(chaps) == 0 and skipped_count > 0:
                    done_msg = f"Tudo já estava importado ({skipped_count} arquivo(s) pulado(s))."
                elif series_count > 1:
                    done_msg = f"Importadas {series_count} séries • {len(chaps)} capítulo(s){skip_note}{err_note}."
                elif ser:
                    done_msg = f"Importado: {len(chaps)} capítulo(s) em \"{ser['title']}\"{skip_note}{err_note}."
                else:
                    done_msg = f"Importados {len(chaps)} capítulo(s){skip_note}{err_note}."

                self._update_job(
                    job.id,
                    status="completed",
                    current_step=max(1, len(chaps)),
                    total_steps=max(1, len(chaps)),
                    progress=100.0,
                    message=done_msg,
                    result_meta={
                        "series_id": int(ser["id"]) if ser else None,
                        "series_title": ser["title"] if ser else "",
                        "series_count": series_count,
                        "series_ids": [int(s["id"]) for s in series_list if s],
                        "series_titles": [s["title"] for s in series_list if s],
                        "chapters_count": len(chaps),
                        "skipped_count": skipped_count,
                        "errors_count": len(errors),
                    },
                )
            except (JobCancelledError, ImportCancelledError):
                self._update_job(job.id, status="cancelled", message="Importação cancelada pelo usuário.")
            except Exception as exc:
                self._update_job(job.id, status="failed", error=str(exc), message=f"Falha: {exc}")

        self._executor.submit(runner)
        return job
