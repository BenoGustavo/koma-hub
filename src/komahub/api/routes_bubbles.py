from __future__ import annotations

import io
import shutil
import threading
import zipfile
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Path as ApiPath, Query, Request
from fastapi.responses import Response
from PIL import Image

from komahub.config import Settings
from komahub.db import Database
from komahub.models import (
    BubbleDetectPageRequest,
    BubblePageUpdate,
    BubbleReorderRequest,
    BubbleScanRequest,
    JobOut,
    KoreaderPluginInstallRequest,
)
from komahub.services.bubbles import (
    detect_page_bubbles,
    get_bubble_ai_status,
    get_default_backend,
)
from komahub.services.bubbles_core import (
    load_bubble_map,
    make_empty_bubble_map,
    path_lock,
    reorder_page_bubbles,
    save_bubble_map_atomic,
    sidecar_path_for_cbz,
    validate_bubble_map,
)
from komahub.services.cbz_loader import (
    list_cbz_image_entries,
    mupdf_natcasecmp_key,
    open_cbz_page_image,
    read_embedded_bubbles_json,
    write_embedded_bubbles_json_atomic,
)
from komahub.services.converter import koreader_partial_md5
from komahub.services.imaging import list_sorted_images

router = APIRouter(tags=["bubbles"])

PLUGIN_DIR_NAME = "komabubbles.koplugin"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "testclient"})
_PAGE_IMAGE_MAX_DIM = 1400
_PAGE_IMAGE_JPEG_QUALITY = 85
_PAGE_IMAGE_CACHE_MAX = 24
_PAGE_IMAGE_CACHE_LOCK = threading.Lock()
_PAGE_IMAGE_CACHE: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ctx(request: Request) -> tuple[Settings, Database]:
    return request.app.state.settings, request.app.state.db


def is_loopback(request: Request) -> bool:
    """Return True when the HTTP client originates from the local loopback interface."""
    host = request.client.host if request.client else ""
    return host in _LOOPBACK_HOSTS


def _is_unc(raw_path: str) -> bool:
    normalized = raw_path.replace("\\", "/")
    stripped = raw_path.strip().replace("\\", "/")
    return normalized.startswith("//") or stripped.startswith("//")


def reject_unc(raw_path: str | None) -> str:
    """Validate that raw_path is non-empty and not a network UNC path."""
    raw = (raw_path or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Caminho não informado.")
    if _is_unc(raw_path or ""):
        raise HTTPException(status_code=400, detail="Caminhos UNC de rede não são permitidos.")
    return raw


def _export_target_roots(db: Database) -> list[Path]:
    roots: list[Path] = []
    for target in db.list_export_targets():
        raw = str(target.get("path") or "").strip()
        if not raw or _is_unc(raw):
            continue
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError:
            continue
        if resolved == resolved.parent:
            continue
        roots.append(resolved)
    return roots


def _allowed_lan_roots(settings: Settings, db: Database) -> list[Path]:
    return [
        settings.exports_dir.resolve(),
        settings.watch_dir.resolve(),
        *_export_target_roots(db),
    ]


def validate_local_path(
    raw_path: str,
    request: Request,
    settings: Settings,
    db: Database,
    *,
    expect_file: bool = False,
    expect_dir: bool = False,
    required_suffix: str | None = None,
    must_exist: bool = True,
) -> Path:
    raw = reject_unc(raw_path)
    candidate = Path(raw).expanduser().resolve()

    if not is_loopback(request):
        if not any(candidate.is_relative_to(root) for root in _allowed_lan_roots(settings, db)):
            raise HTTPException(
                status_code=403,
                detail="Acesso negado: caminho fora dos diretórios permitidos na rede local.",
            )

    if must_exist and not candidate.exists():
        raise HTTPException(status_code=404, detail="Arquivo ou pasta não encontrado.")
    if expect_file and not candidate.is_file():
        raise HTTPException(status_code=400, detail="O caminho informado não é um arquivo.")
    if expect_dir and not candidate.is_dir():
        raise HTTPException(status_code=400, detail="O caminho informado não é uma pasta.")
    if required_suffix and candidate.suffix.lower() != required_suffix.lower():
        raise HTTPException(
            status_code=400,
            detail=f"Formato inválido: esperado arquivo '{required_suffix}'.",
        )
    return candidate


def validate_plugin_install_dir(raw_path: str, request: Request, db: Database) -> Path:
    raw = reject_unc(raw_path)
    dest = Path(raw).expanduser().resolve()

    if not is_loopback(request):
        if not any(dest.is_relative_to(root) for root in _export_target_roots(db)):
            raise HTTPException(
                status_code=403,
                detail="Acesso negado: destino fora de uma pasta USB registrada.",
            )

    has_plugins_basename = dest.name.lower() == "plugins"
    has_koreader_part = any(part.lower() == "koreader" for part in dest.parts)
    if not (has_plugins_basename or has_koreader_part):
        raise HTTPException(
            status_code=400,
            detail="O destino deve ser uma pasta 'plugins' ou estar dentro de uma pasta 'koreader'.",
        )
    return dest


def resolve_cbz_target(
    path: str | None,
    export_id: int | None,
    request: Request,
    settings: Settings,
    db: Database,
) -> tuple[Path, dict[str, Any] | None]:
    if export_id is not None:
        exp = db.get_export(export_id)
        if not exp:
            raise HTTPException(status_code=404, detail="Exportação não encontrada.")
        if str(exp.get("format") or "").lower() != "cbz":
            raise HTTPException(
                status_code=400,
                detail="A exportação selecionada não está no formato CBZ.",
            )
        cbz_path = Path(exp["file_path"]).resolve()
        if not cbz_path.is_file():
            raise HTTPException(status_code=404, detail="Arquivo CBZ exportado não encontrado no disco.")
        return (cbz_path, exp)

    if path is not None and path.strip():
        cbz_path = validate_local_path(
            path,
            request,
            settings,
            db,
            expect_file=True,
            required_suffix=".cbz",
        )
        return (cbz_path, None)

    raise HTTPException(status_code=400, detail="Informe 'path' ou 'export_id'.")


def _load_cbz_bubble_map(
    cbz_path: Path,
    page_count: int,
    *,
    prefer_embedded: bool,
    default_direction: str = "rtl",
) -> tuple[str, dict[str, Any]]:
    sidecar = sidecar_path_for_cbz(cbz_path)

    def _try_sidecar() -> dict[str, Any] | None:
        return load_bubble_map(sidecar, expected_pages=page_count)

    def _try_embedded() -> dict[str, Any] | None:
        raw = read_embedded_bubbles_json(cbz_path)
        return validate_bubble_map(raw, expected_pages=page_count) if raw is not None else None

    order = (
        (("embedded", _try_embedded), ("sidecar", _try_sidecar))
        if prefer_embedded
        else (("sidecar", _try_sidecar), ("embedded", _try_embedded))
    )
    for source_name, loader in order:
        loaded = loader()
        if loaded is not None:
            return (source_name, loaded)

    return ("none", make_empty_bubble_map(source_pages=page_count, direction=default_direction))


def _clamp_page_bubbles(bubbles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    validated = validate_bubble_map(
        {
            "schema_version": 1,
            "source_pages": 1,
            "pages": {"1": {"bubbles": bubbles}},
        }
    )
    if not validated:
        return []
    return list(validated["pages"]["1"]["bubbles"])


def _apply_page_update(
    bmap: dict[str, Any],
    page_num: int,
    payload: BubblePageUpdate,
    width: int,
    height: int,
) -> dict[str, Any]:
    if payload.direction is not None:
        bmap["direction"] = payload.direction
    cleaned_bubbles = _clamp_page_bubbles([b.model_dump() for b in payload.bubbles])
    page_data: dict[str, Any] = {
        "w": int(width),
        "h": int(height),
        "spread": (width / max(1, height)) >= 1.25,
        "edited": bool(payload.edited),
        "bubbles": cleaned_bubbles,
    }
    pages = bmap.setdefault("pages", {})
    pages[str(page_num)] = page_data
    bmap["manually_edited"] = any(isinstance(p, dict) and bool(p.get("edited")) for p in pages.values())
    bmap["updated_at"] = _utc_now_iso()
    return page_data


def _list_cbz_entries_or_400(cbz_path: Path, *, is_managed_export: bool = False) -> list[str]:
    try:
        return list_cbz_image_entries(cbz_path)
    except ValueError as exc:
        detail = (
            "Arquivo CBZ da exportação inválido ou corrompido."
            if is_managed_export
            else str(exc)
        )
        raise HTTPException(status_code=400, detail=detail) from exc


def _resolve_page_or_400(page_num: int, total_pages: int) -> None:
    if page_num < 1 or page_num > total_pages:
        raise HTTPException(
            status_code=400,
            detail=f"Página {page_num} fora do intervalo (1..{total_pages}).",
        )


def _export_default_direction(db: Database, exp: dict[str, Any] | None) -> str:
    if not exp:
        return "rtl"
    series = db.get_series(int(exp["series_id"]))
    return str((series or {}).get("reading_direction") or "rtl")


def _get_cached_page_jpeg(
    cbz_path: Path,
    page: int,
    *,
    is_managed_export: bool = False,
) -> bytes:
    with path_lock(cbz_path):
        try:
            mtime_ns = cbz_path.stat().st_mtime_ns
        except OSError as exc:
            raise HTTPException(status_code=404, detail="Arquivo CBZ não encontrado.") from exc

        cache_key = (str(cbz_path), mtime_ns, page)
        with _PAGE_IMAGE_CACHE_LOCK:
            cached = _PAGE_IMAGE_CACHE.get(cache_key)
            if cached is not None:
                _PAGE_IMAGE_CACHE.move_to_end(cache_key)
                return cached

        entries = _list_cbz_entries_or_400(cbz_path, is_managed_export=is_managed_export)
        _resolve_page_or_400(page, len(entries))
        try:
            with zipfile.ZipFile(cbz_path, "r") as zf:
                img = open_cbz_page_image(zf, entries[page - 1])
        except (ValueError, zipfile.BadZipFile, OSError) as exc:
            detail = (
                "Não foi possível ler a página do CBZ da exportação."
                if is_managed_export
                else str(exc)
            )
            raise HTTPException(status_code=400, detail=detail) from exc

    img.thumbnail((_PAGE_IMAGE_MAX_DIM, _PAGE_IMAGE_MAX_DIM), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=_PAGE_IMAGE_JPEG_QUALITY)
    jpeg_bytes = buf.getvalue()

    with _PAGE_IMAGE_CACHE_LOCK:
        _PAGE_IMAGE_CACHE[cache_key] = jpeg_bytes
        _PAGE_IMAGE_CACHE.move_to_end(cache_key)
        while len(_PAGE_IMAGE_CACHE) > _PAGE_IMAGE_CACHE_MAX:
            _PAGE_IMAGE_CACHE.popitem(last=False)

    return jpeg_bytes


def resolve_plugin_source_dir(settings: Settings) -> Path:
    candidates = (
        settings.project_root / "koreader-plugin" / PLUGIN_DIR_NAME,
        Path(__file__).resolve().parents[3] / "koreader-plugin" / PLUGIN_DIR_NAME,
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise HTTPException(
        status_code=404,
        detail=f"Diretório do plugin '{PLUGIN_DIR_NAME}' não encontrado.",
    )


def install_koreader_plugin(src_dir: Path, dest_dir: Path) -> dict[str, Any]:
    target_plugin_dir = dest_dir if dest_dir.name.lower() == PLUGIN_DIR_NAME.lower() else (dest_dir / PLUGIN_DIR_NAME)
    target_plugin_dir.mkdir(parents=True, exist_ok=True)
    copied_files: list[str] = []
    for item in sorted(p for p in src_dir.rglob("*") if p.is_file()):
        rel = item.relative_to(src_dir)
        out_file = target_plugin_dir / rel
        out_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, out_file)
        copied_files.append(rel.as_posix())
    return {
        "installed": True,
        "destination": str(target_plugin_dir),
        "files": copied_files,
    }


@router.get("/api/bubbles/status")
def get_bubbles_status(request: Request):
    settings, _ = _ctx(request)
    return get_bubble_ai_status(settings)


@router.post("/api/bubbles/models/download", response_model=JobOut, status_code=202)
def download_bubbles_models_route(request: Request):
    return request.app.state.jobs.submit_bubble_model_download()


@router.post("/api/bubbles/scan/chapter/{chapter_id}", response_model=JobOut, status_code=202)
def scan_chapter_bubbles_route(request: Request, chapter_id: int, payload: BubbleScanRequest):
    _, db = _ctx(request)
    if not db.get_chapter(chapter_id):
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    try:
        return request.app.state.jobs.submit_bubble_scan_chapter(chapter_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/bubbles/scan/cbz", response_model=JobOut, status_code=202)
def scan_cbz_bubbles_route(request: Request, payload: BubbleScanRequest):
    settings, db = _ctx(request)
    if not payload.path:
        raise HTTPException(status_code=400, detail="Informe o caminho do arquivo CBZ ou pasta.")
    target = validate_local_path(payload.path, request, settings, db)
    if target.is_file() and target.suffix.lower() != ".cbz":
        raise HTTPException(status_code=400, detail="Formato inválido: esperado arquivo '.cbz' ou pasta.")
    try:
        return request.app.state.jobs.submit_bubble_scan_cbz(target, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/bubbles/detect-page")
def detect_single_page_route(request: Request, payload: BubbleDetectPageRequest):
    settings, db = _ctx(request)
    if payload.path is not None:
        validated_path = validate_local_path(
            payload.path,
            request,
            settings,
            db,
            expect_file=True,
            required_suffix=".cbz",
        )
    else:
        validated_path = None

    if payload.chapter_id is not None:
        chap = db.get_chapter(payload.chapter_id)
        if not chap:
            raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
        images = list_sorted_images(Path(chap["folder_path"]))
        _resolve_page_or_400(payload.page, len(images))
        with Image.open(images[payload.page - 1]) as raw_img:
            img = raw_img.convert("RGB")
    else:
        if payload.export_id is not None:
            cbz_path, exp = resolve_cbz_target(None, payload.export_id, request, settings, db)
            is_managed_export = exp is not None
        elif validated_path is not None:
            cbz_path = validated_path
            is_managed_export = False
        else:
            raise HTTPException(status_code=400, detail="Informe 'chapter_id', 'export_id' ou 'path'.")

        with path_lock(cbz_path):
            entries = _list_cbz_entries_or_400(cbz_path, is_managed_export=is_managed_export)
            _resolve_page_or_400(payload.page, len(entries))
            try:
                with zipfile.ZipFile(cbz_path, "r") as zf:
                    img = open_cbz_page_image(zf, entries[payload.page - 1])
            except (ValueError, zipfile.BadZipFile, OSError) as exc:
                detail = (
                    "Não foi possível ler a página do CBZ da exportação."
                    if is_managed_export
                    else str(exc)
                )
                raise HTTPException(status_code=400, detail=detail) from exc

    backend = get_default_backend(settings)
    detected = detect_page_bubbles(
        img,
        backend=backend,
        direction=payload.direction,
        conf_threshold=payload.confidence,
        include_free_text=payload.include_free_text,
    )
    w, h = img.size
    return {
        "page": payload.page,
        "w": w,
        "h": h,
        "spread": (w / max(1, h)) >= 1.25,
        "edited": False,
        "bubbles": detected["bubbles"],
    }


@router.get("/api/bubbles/cbz/list")
def list_cbz_bubbles_route(request: Request, dir: str = Query(...)):
    settings, db = _ctx(request)
    target_dir = validate_local_path(dir, request, settings, db, expect_dir=True)
    root_resolved = target_dir.resolve()
    cbz_files: list[Path] = []
    for p in target_dir.iterdir():
        if p.suffix.lower() != ".cbz":
            continue
        try:
            resolved = p.resolve()
            if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
                continue
        except OSError:
            continue
        cbz_files.append(p)
    cbz_files.sort(key=lambda p: mupdf_natcasecmp_key(p.name))
    items: list[dict[str, Any]] = []
    for cbz_file in cbz_files:
        with path_lock(cbz_file):
            bmap = load_bubble_map(sidecar_path_for_cbz(cbz_file))
            if bmap is None:
                raw_emb = read_embedded_bubbles_json(cbz_file)
                bmap = validate_bubble_map(raw_emb) if raw_emb is not None else None

            has_bubbles = bmap is not None
            bubble_count = (
                sum(len(pg.get("bubbles", [])) for pg in bmap["pages"].values())
                if bmap is not None
                else 0
            )
            manually_edited = bool(bmap.get("manually_edited", False)) if bmap is not None else False
            if bmap is not None:
                page_count = int(bmap.get("source_pages") or 0)
            else:
                try:
                    page_count = len(list_cbz_image_entries(cbz_file))
                except ValueError:
                    page_count = 0
            size_bytes = cbz_file.stat().st_size

        items.append(
            {
                "path": str(cbz_file),
                "name": cbz_file.name,
                "size_bytes": size_bytes,
                "has_bubbles": has_bubbles,
                "bubble_count": bubble_count,
                "page_count": page_count,
                "manually_edited": manually_edited,
            }
        )
    return {"dir": str(target_dir), "items": items}


@router.get("/api/bubbles/chapter/{chapter_id}")
def get_chapter_bubbles_route(request: Request, chapter_id: int):
    _, db = _ctx(request)
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    series = db.get_series(int(chap["series_id"]))
    direction = str((series or {}).get("reading_direction") or "rtl")
    folder = Path(chap["folder_path"])
    bpath = folder / "bubbles.json"
    with path_lock(bpath):
        page_count = len(list_sorted_images(folder))
        bmap = load_bubble_map(bpath, expected_pages=page_count)
    if bmap is None:
        bmap = make_empty_bubble_map(source_pages=page_count, direction=direction)
    return {
        "chapter_id": chapter_id,
        "page_count": page_count,
        "direction": bmap["direction"],
        "data": bmap,
    }


@router.put("/api/bubbles/chapter/{chapter_id}/page/{page_num}")
def update_chapter_page_bubbles_route(
    request: Request,
    chapter_id: int,
    payload: BubblePageUpdate,
    page_num: int = ApiPath(..., ge=1),
):
    _, db = _ctx(request)
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    folder = Path(chap["folder_path"])
    images = list_sorted_images(folder)
    page_count = len(images)
    _resolve_page_or_400(page_num, page_count)

    with Image.open(images[page_num - 1]) as img:
        w, h = img.size

    series = db.get_series(int(chap["series_id"]))
    direction = str((series or {}).get("reading_direction") or "rtl")
    bpath = folder / "bubbles.json"
    with path_lock(bpath):
        bmap = load_bubble_map(bpath, expected_pages=page_count)
        if bmap is None:
            bmap = make_empty_bubble_map(source_pages=page_count, direction=direction)

        page_data = _apply_page_update(bmap, page_num, payload, w, h)
        save_bubble_map_atomic(bpath, bmap)
    return {
        "saved": True,
        "page": page_num,
        "page_data": page_data,
        "manually_edited": bmap["manually_edited"],
    }


@router.get("/api/bubbles/cbz")
def get_cbz_bubbles_route(
    request: Request,
    path: str | None = Query(default=None),
    export_id: int | None = Query(default=None),
):
    settings, db = _ctx(request)
    cbz_path, exp = resolve_cbz_target(path, export_id, request, settings, db)
    with path_lock(cbz_path):
        entries = _list_cbz_entries_or_400(cbz_path, is_managed_export=exp is not None)
        page_count = len(entries)
        source, bmap = _load_cbz_bubble_map(
            cbz_path,
            page_count,
            prefer_embedded=exp is not None,
            default_direction=_export_default_direction(db, exp),
        )
    return {
        "source": source,
        "page_count": page_count,
        "direction": bmap["direction"],
        "export_id": int(exp["id"]) if exp is not None else None,
        "data": bmap,
    }


@router.get("/api/bubbles/cbz/page-image")
def get_cbz_page_image_route(
    request: Request,
    path: str | None = Query(default=None),
    export_id: int | None = Query(default=None),
    page: int = Query(..., ge=1),
):
    settings, db = _ctx(request)
    cbz_path, exp = resolve_cbz_target(path, export_id, request, settings, db)
    jpeg_bytes = _get_cached_page_jpeg(cbz_path, page, is_managed_export=exp is not None)
    return Response(content=jpeg_bytes, media_type="image/jpeg")


@router.put("/api/bubbles/cbz/page")
def update_cbz_page_bubbles_route(
    request: Request,
    payload: BubblePageUpdate,
    path: str | None = Query(default=None),
    export_id: int | None = Query(default=None),
    page: int = Query(..., ge=1),
):
    settings, db = _ctx(request)
    cbz_path, exp = resolve_cbz_target(path, export_id, request, settings, db)
    is_managed_export = exp is not None
    with path_lock(cbz_path):
        entries = _list_cbz_entries_or_400(cbz_path, is_managed_export=is_managed_export)
        page_count = len(entries)
        _resolve_page_or_400(page, page_count)

        try:
            with zipfile.ZipFile(cbz_path, "r") as zf:
                img = open_cbz_page_image(zf, entries[page - 1])
                w, h = img.size
        except (ValueError, zipfile.BadZipFile, OSError) as exc:
            detail = (
                "Não foi possível ler a página do CBZ da exportação."
                if is_managed_export
                else str(exc)
            )
            raise HTTPException(status_code=400, detail=detail) from exc

        _, bmap = _load_cbz_bubble_map(
            cbz_path,
            page_count,
            prefer_embedded=is_managed_export,
            default_direction=_export_default_direction(db, exp),
        )
        page_data = _apply_page_update(bmap, page, payload, w, h)

        if exp is not None:
            try:
                write_embedded_bubbles_json_atomic(cbz_path, bmap)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail="Não foi possível atualizar o CBZ da exportação.",
                ) from exc
            sidecar_path_for_cbz(cbz_path).unlink(missing_ok=True)
            file_size = cbz_path.stat().st_size
            doc_hash = koreader_partial_md5(cbz_path)
            db.update_export_file_meta(int(exp["id"]), file_size, doc_hash)
            target = "embedded"
        else:
            save_bubble_map_atomic(sidecar_path_for_cbz(cbz_path), bmap)
            target = "sidecar"

    return {
        "saved": True,
        "page": page,
        "page_data": page_data,
        "manually_edited": bmap["manually_edited"],
        "target": target,
    }


@router.post("/api/bubbles/reorder")
def reorder_bubbles_route(payload: BubbleReorderRequest):
    ordered = reorder_page_bubbles(
        [b.model_dump() for b in payload.bubbles],
        [],
        page_w=payload.page_w,
        page_h=payload.page_h,
        direction=payload.direction,
    )
    return {"bubbles": ordered}


@router.get("/api/koreader/komabubbles.zip")
def download_koreader_plugin_zip(request: Request):
    settings, _ = _ctx(request)
    src_dir = resolve_plugin_source_dir(settings)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(p for p in src_dir.rglob("*") if p.is_file()):
            rel = item.relative_to(src_dir).as_posix()
            zf.write(item, arcname=f"{PLUGIN_DIR_NAME}/{rel}")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{PLUGIN_DIR_NAME}.zip"'},
    )


@router.post("/api/koreader/install-plugin")
def install_koreader_plugin_route(request: Request, payload: KoreaderPluginInstallRequest):
    settings, db = _ctx(request)
    dest = validate_plugin_install_dir(payload.target_dir, request, db)
    src_dir = resolve_plugin_source_dir(settings)
    return install_koreader_plugin(src_dir, dest)
