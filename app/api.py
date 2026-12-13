"""JSON API.

Нужен для проверок работоспособности и для скриптов: страницы сюда
не ходят, всё рендерится на сервере.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request

from . import db
from .deps import get_conn
from .timestamps import get_tz, iso_utc, to_local

router = APIRouter(prefix="/api")


@router.get("/health")
def health(request: Request):
    detector = request.app.state.detector
    return {
        "ok": True,
        "model": detector.model_path.name,
        "model_ready": detector.ready,
        "db": str(request.app.state.settings.db_path),
    }


@router.get("/summary")
def summary(days: int = 7, conn=Depends(get_conn)):
    since = iso_utc(datetime.now(timezone.utc) - timedelta(days=max(days, 1)))
    return db.summary(conn, since)


@router.get("/activity")
def activity(request: Request, days: int = 7, camera: str = "", conn=Depends(get_conn)):
    settings = request.app.state.settings
    tz = get_tz(settings.timezone)
    now = datetime.now(timezone.utc)
    rows = db.detections_window(
        conn,
        iso_utc(now - timedelta(days=max(days, 1))),
        iso_utc(now),
        camera or None,
    )
    animals = [0] * 24
    people = [0] * 24
    for row in rows:
        local = to_local(row["taken_at"], tz)
        if local is None:
            continue
        bucket = animals if row["group_name"] == "animal" else people
        bucket[local.hour] += 1
    return {"hours": list(range(24)), "animals": animals, "people": people}


@router.get("/detections")
def detections(
    limit: int = 20,
    camera: str = "",
    group: str = "",
    conn=Depends(get_conn),
):
    limit = min(max(limit, 1), 100)
    filters = db.ImageFilter(camera_id=camera or None, group=group or None)
    rows, total = db.query_images(conn, filters, page=1, per_page=limit)
    return {"total": total, "items": rows}


@router.get("/alerts")
def alerts(status: str = "active", limit: int = 20, conn=Depends(get_conn)):
    status = "all" if status == "all" else "active"
    limit = min(max(limit, 1), 200)
    return {"items": db.list_alerts(conn, status, limit=limit)}


@router.post("/alerts/{alert_id}/ack")
def ack(alert_id: int, conn=Depends(get_conn)):
    db.ack_alert(conn, alert_id)
    return {"ok": True}
