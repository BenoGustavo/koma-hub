from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from komahub.api.routes_collections import resolve_profile_id
from komahub.models import ReadingProgressOut, ReadingProgressUpdate

router = APIRouter(tags=["sync"])


class KosyncUserCreate(BaseModel):
    username: str
    password: str


class KosyncProgressPayload(BaseModel):
    document: str
    progress: str
    percentage: float = 0.0
    device: str = ""
    device_id: str = ""


def _require_kosync_auth(request: Request, x_auth_user: str | None, x_auth_key: str | None) -> str:
    if not x_auth_user or not x_auth_key:
        raise HTTPException(status_code=401, detail="Unauthorized")
    db = request.app.state.db
    if not db.verify_kosync_user(x_auth_user, x_auth_key):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return x_auth_user


# ---- Native KOReader Progress Sync Server Protocol (/kosync/*) ----


@router.post("/kosync/users/create", status_code=201)
def kosync_create_user(request: Request, payload: KosyncUserCreate):
    db = request.app.state.db
    if not payload.username.strip() or not payload.password.strip():
        raise HTTPException(status_code=400, detail="Invalid request")
    created = db.create_kosync_user(payload.username, payload.password)
    if not created:
        raise HTTPException(status_code=409, detail="Username is already registered.")
    return {"username": payload.username}


@router.get("/kosync/users/auth")
def kosync_auth_user(
    request: Request,
    x_auth_user: str | None = Header(default=None),
    x_auth_key: str | None = Header(default=None),
):
    _require_kosync_auth(request, x_auth_user, x_auth_key)
    return {"authorized": "OK"}


@router.put("/kosync/syncs/progress")
def kosync_put_progress(
    request: Request,
    payload: KosyncProgressPayload,
    x_auth_user: str | None = Header(default=None),
    x_auth_key: str | None = Header(default=None),
):
    username = _require_kosync_auth(request, x_auth_user, x_auth_key)
    db = request.app.state.db
    ts = int(time.time())
    db.upsert_kosync_progress(
        username=username,
        document=payload.document,
        progress=payload.progress,
        percentage=payload.percentage,
        device=payload.device,
        device_id=payload.device_id,
        timestamp=ts,
    )
    return {"document": payload.document, "timestamp": ts}


@router.get("/kosync/syncs/progress/{document}")
def kosync_get_progress(
    request: Request,
    document: str,
    x_auth_user: str | None = Header(default=None),
    x_auth_key: str | None = Header(default=None),
):
    username = _require_kosync_auth(request, x_auth_user, x_auth_key)
    db = request.app.state.db
    row = db.get_kosync_progress(username, document)
    if not row:
        return {}
    return {
        "document": row["document"],
        "progress": row["progress"],
        "percentage": row["percentage"],
        "device": row["device"],
        "device_id": row["device_id"],
        "timestamp": row["timestamp"],
    }


@router.get("/api/kosync/activity")
def list_kosync_activity(request: Request) -> list[dict[str, Any]]:
    db = request.app.state.db
    return db.list_all_kosync_progress()


# ---- Built-in Web Manga Reader Progress ----


@router.get("/api/progress/{series_id}", response_model=list[ReadingProgressOut])
def list_web_reading_progress(request: Request, series_id: int):
    db = request.app.state.db
    return db.list_series_progress(series_id, profile_id=resolve_profile_id(request))


@router.put("/api/progress", response_model=ReadingProgressOut)
def save_web_reading_progress(request: Request, payload: ReadingProgressUpdate):
    db = request.app.state.db
    if not db.get_chapter(payload.chapter_id):
        raise HTTPException(status_code=404, detail="Capítulo não encontrado.")
    return db.upsert_reading_progress(
        series_id=payload.series_id,
        chapter_id=payload.chapter_id,
        page_index=payload.page_index,
        total_pages=payload.total_pages,
        mode=payload.mode,
        profile_id=resolve_profile_id(request),
    )
