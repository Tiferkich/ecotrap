"""Страницы приложения.

Здесь только запросы к базе и рендер шаблонов: вся обработка кадров
живёт в app/ingest.py, правила — в app/rules.py.
"""
from __future__ import annotations

import csv
import io
import logging
import math
import re
import shutil
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import yaml
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from . import charts, db, ingest
from . import rules as rules_mod
from .config import ConfigError, Settings
from .deps import get_conn, get_detector, get_settings
from .timestamps import get_tz, iso_utc, to_local

log = logging.getLogger(__name__)

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

TIME_SOURCE_RU = {
    "manifest": "манифест источника",
    "manifest-date": "дата из манифеста",
    "inat": "iNaturalist",
    "inat-date": "дата наблюдения",
    "exif": "EXIF",
    "filename": "имя файла",
    "mtime": "дата файла",
}
ZONE_RU = {
    "protected": "охраняемая",
    "buffer": "буферная",
    "open": "открытая",
    "unknown": "не указана",
}
GROUP_LABELS = [("", "все"), ("animal", "животные"), ("person", "люди"), ("vehicle", "техника")]

MAP_WIDTH = 900
MAP_HEIGHT = 340
PAGE_SIZE = 24
ALL_TIME = "1970-01-01T00:00:00+00:00"
PERIODS = [(7, "7 дней"), (30, "30 дней"), (90, "90 дней"), (0, "всё время")]


def _fmt_dt(value, tz_name: str, fmt: str = "%d.%m.%Y %H:%M") -> str:
    local = to_local(value, get_tz(tz_name))
    return local.strftime(fmt) if local else "—"


@pass_context
def _dt_filter(ctx, value, fmt: str = "%d.%m.%Y %H:%M") -> str:
    settings: Settings | None = ctx.get("settings")
    return _fmt_dt(value, settings.timezone if settings else "Europe/Moscow", fmt)


@pass_context
def _date_filter(ctx, value) -> str:
    return _dt_filter(ctx, value, "%d.%m.%Y")


templates.env.filters["dt"] = _dt_filter
templates.env.filters["d"] = _date_filter
templates.env.filters["severity_ru"] = lambda value: rules_mod.SEVERITY_RU.get(value, value)
templates.env.filters["time_source_ru"] = lambda value: TIME_SOURCE_RU.get(value, value)
templates.env.filters["zone_ru"] = lambda value: ZONE_RU.get(value, value)
templates.env.filters["group_ru"] = lambda value: dict(GROUP_LABELS).get(value, value)


def _context(request: Request, conn, active_page: str, **extra) -> dict:
    settings: Settings = request.app.state.settings
    return {
        "request": request,
        "settings": settings,
        "page": active_page,
        "title": settings.title,
        "open_alerts": db.alert_counts(conn)["open"],
        **extra,
    }


def _rules_state(settings: Settings) -> tuple[rules_mod.Rules | None, str | None]:
    try:
        return rules_mod.load_rules(settings.rules_path), None
    except (rules_mod.RulesError, ConfigError, OSError) as exc:
        return None, str(exc)


def _parse_day(value: str | None, tz):
    if not value:
        return None
    try:
        day = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None
    return day.replace(tzinfo=tz)


def _filters(
    camera: str, group: str, species: str, date_from: str, date_to: str, tz
) -> db.ImageFilter:
    start = _parse_day(date_from, tz)
    end = _parse_day(date_to, tz)
    return db.ImageFilter(
        camera_id=camera or None,
        group=group if group in {"animal", "person", "vehicle"} else None,
        class_name=species or None,
        date_from=iso_utc(start) if start else None,
        date_to=iso_utc(end + timedelta(days=1)) if end else None,
    )


def _map_points(cameras: list[dict]) -> dict:
    located = [c for c in cameras if c.get("lat") and c.get("lon")]
    if not located:
        return {"width": MAP_WIDTH, "height": MAP_HEIGHT, "points": []}

    lats = [c["lat"] for c in located]
    lons = [c["lon"] for c in located]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    pad_x, pad_y = 110, 60
    span_x = max(max_lon - min_lon, 1e-4)
    span_y = max(max_lat - min_lat, 1e-4)

    points = []
    for camera in located:
        x = pad_x + (camera["lon"] - min_lon) / span_x * (MAP_WIDTH - 2 * pad_x)
        y = MAP_HEIGHT - pad_y - (camera["lat"] - min_lat) / span_y * (MAP_HEIGHT - 2 * pad_y)
        points.append(
            {
                "x": round(x),
                "y": round(y),
                "name": camera["name"],
                "zone": camera["zone"],
            }
        )
    return {"width": MAP_WIDTH, "height": MAP_HEIGHT, "points": points}


# --- страницы ---------------------------------------------------------------

@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, days: int = 90, conn=Depends(get_conn)):
    if days not in {value for value, _ in PERIODS}:
        days = 90
    summary = db.summary(conn, ALL_TIME)
    empty_share = round(summary["empty"] / summary["images"] * 100) if summary["images"] else 0
    recent, _ = db.query_images(conn, db.ImageFilter(), page=1, per_page=6)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        _context(
            request,
            conn,
            "dashboard",
            summary=summary,
            empty_share=empty_share,
            alerts=db.list_alerts(conn, "active", limit=5),
            recent=recent,
            days=days,
            days_label=dict(PERIODS)[days],
            periods=PERIODS,
        ),
    )


@router.get("/detections", response_class=HTMLResponse)
def detections_page(
    request: Request,
    camera: str = "",
    group: str = "",
    species: str = "",
    date_from: str = "",
    date_to: str = "",
    page: int = 1,
    conn=Depends(get_conn),
):
    settings: Settings = request.app.state.settings
    tz = get_tz(settings.timezone)
    page = max(page, 1)
    filters = _filters(camera, group, species, date_from, date_to, tz)
    rows, total = db.query_images(conn, filters, page=page, per_page=PAGE_SIZE)
    pages = max(1, math.ceil(total / PAGE_SIZE))

    query = {
        "camera": camera,
        "group": group,
        "species": species,
        "date_from": date_from,
        "date_to": date_to,
    }
    base_query = urlencode({key: value for key, value in query.items() if value})

    return templates.TemplateResponse(
        request,
        "detections.html",
        _context(
            request,
            conn,
            "detections",
            rows=rows,
            total=total,
            page=page,
            pages=pages,
            base_query=base_query,
            q=query,
            cameras=db.list_cameras(conn),
            species_list=db.distinct_species(conn),
            groups=GROUP_LABELS,
        ),
    )


@router.get("/detections/{image_id}", response_class=HTMLResponse)
def detection_detail(image_id: int, request: Request, conn=Depends(get_conn)):
    image = db.get_image(conn, image_id)
    if image is None:
        raise HTTPException(status_code=404, detail="кадр не найден")
    return templates.TemplateResponse(
        request,
        "detection_detail.html",
        _context(
            request,
            conn,
            "detections",
            image=image,
            detections=db.get_detections(conn, image_id),
            alerts=db.alerts_for_image(conn, image_id),
        ),
    )


@router.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request, conn=Depends(get_conn)):
    cameras = [camera for camera in db.list_cameras(conn) if camera["active"]]
    return templates.TemplateResponse(
        request, "upload.html", _context(request, conn, "upload", cameras=cameras)
    )


@router.post("/upload", response_class=HTMLResponse)
def upload_files(
    request: Request,
    camera_id: str = Form(...),
    files: list[UploadFile] = File(...),
    conn=Depends(get_conn),
    detector=Depends(get_detector),
):
    settings: Settings = request.app.state.settings
    started = datetime.now(timezone.utc)
    clock = time.perf_counter()

    saved: list[Path] = []
    errors: list[str] = []
    for upload in files:
        path, error = _save_upload(upload, settings)
        if path is not None:
            saved.append(path)
        if error:
            errors.append(error)

    stats = ingest.IngestStats()
    if saved:
        rules, rules_error = _rules_state(settings)
        if rules_error:
            log.warning("правила не загрузились, алерты не считаем: %s", rules_error)
        stats = ingest.ingest_files(
            saved,
            camera_id,
            settings,
            detector,
            conn,
            rules=rules,
            tz=get_tz(settings.timezone),
        )

    camera = db.get_camera(conn, camera_id)
    return templates.TemplateResponse(
        request,
        "upload_result.html",
        _context(
            request,
            conn,
            "upload",
            stats=stats,
            errors=errors,
            camera_name=camera["name"] if camera else camera_id,
            elapsed=round(time.perf_counter() - clock, 1),
            alerts=db.list_alerts(conn, "all", limit=20, since=iso_utc(started)),
        ),
    )


def _save_upload(upload: UploadFile, settings: Settings) -> tuple[Path | None, str | None]:
    name = upload.filename or "файл"
    suffix = Path(name).suffix.lower()
    if suffix not in ingest.IMAGE_SUFFIXES:
        return None, f"{name}: не картинка ({suffix or 'без расширения'})"

    target = settings.uploads_dir / f"upload-{uuid.uuid4().hex}{suffix}"
    limit = settings.upload_limit_mb * 1024 * 1024
    size = 0
    try:
        with target.open("wb") as fh:
            while True:
                chunk = upload.file.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise ValueError(f"{name}: больше {settings.upload_limit_mb} МБ")
                fh.write(chunk)
    except Exception as exc:
        target.unlink(missing_ok=True)
        return None, str(exc)
    return target, None


@router.get("/alerts", response_class=HTMLResponse)
def alerts_page(request: Request, status: str = "active", conn=Depends(get_conn)):
    status = "all" if status == "all" else "active"
    return templates.TemplateResponse(
        request,
        "alerts.html",
        _context(
            request,
            conn,
            "alerts",
            status=status,
            rows=db.list_alerts(conn, status, limit=200),
            counts=db.alert_counts(conn),
        ),
    )


@router.post("/alerts/{alert_id}/ack")
def ack_alert(alert_id: int, status: str = Form("active"), conn=Depends(get_conn)):
    db.ack_alert(conn, alert_id)
    return RedirectResponse(f"/alerts?status={status}", status_code=303)


@router.post("/alerts/ack-all")
def ack_all(conn=Depends(get_conn)):
    db.ack_all(conn)
    return RedirectResponse("/alerts?status=active", status_code=303)


@router.get("/cameras", response_class=HTMLResponse)
def cameras_page(request: Request, conn=Depends(get_conn)):
    cameras = db.list_cameras(conn)
    stats = db.camera_stats(conn)
    last_seen = db.camera_last_seen(conn)
    rows = [
        {
            "camera": camera,
            "stats": stats.get(camera["id"], {}),
            "last_seen": last_seen.get(camera["id"]),
        }
        for camera in cameras
    ]
    return templates.TemplateResponse(
        request,
        "cameras.html",
        _context(request, conn, "cameras", rows=rows, map=_map_points(cameras)),
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    saved: str = "",
    checked: str = "",
    check_error: str = "",
    conn=Depends(get_conn),
):
    settings: Settings = request.app.state.settings
    text = (
        settings.rules_path.read_text(encoding="utf-8")
        if settings.rules_path.exists()
        else ""
    )
    current, error = _rules_state(settings)
    return templates.TemplateResponse(
        request,
        "settings.html",
        _context(
            request,
            conn,
            "settings",
            rules_text=text,
            current=current,
            error=error,
            saved=bool(saved),
            checked=int(checked) if checked.isdigit() else None,
            check_error=bool(check_error),
        ),
    )


@router.post("/settings", response_class=HTMLResponse)
def save_settings(request: Request, rules_text: str = Form(...), conn=Depends(get_conn)):
    settings: Settings = request.app.state.settings
    try:
        parsed = yaml.safe_load(rules_text) or {}
        if not isinstance(parsed, dict):
            raise rules_mod.RulesError("на верхнем уровне ожидался словарь")
        rules_mod.parse_rules(parsed)
    except (yaml.YAMLError, rules_mod.RulesError) as exc:
        return templates.TemplateResponse(
            request,
            "settings.html",
            _context(
                request,
                conn,
                "settings",
                rules_text=rules_text,
                current=None,
                error=f"не сохранено: {exc}",
                saved=False,
                checked=None,
                check_error=False,
            ),
        )

    backups = settings.data_dir / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    if settings.rules_path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(settings.rules_path, backups / f"rules-{stamp}.yaml")
    settings.rules_path.write_text(rules_text, encoding="utf-8")
    return RedirectResponse("/settings?saved=1", status_code=303)


@router.post("/settings/check")
def check_rules(request: Request, conn=Depends(get_conn)):
    settings: Settings = request.app.state.settings
    rules, error = _rules_state(settings)
    if rules is None or error:
        return RedirectResponse("/settings?check_error=1", status_code=303)
    created = rules_mod.check_aggregate(conn, rules, get_tz(settings.timezone))
    return RedirectResponse(f"/settings?checked={len(created)}", status_code=303)


# --- графики и файлы --------------------------------------------------------

@router.get("/chart/activity.png")
def activity_chart(request: Request, days: int = 90, camera: str = "", conn=Depends(get_conn)):
    settings: Settings = request.app.state.settings
    days = max(0, min(days, 36500))
    path = charts.activity_png(conn, settings, days=days, camera_id=camera or None)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/chart/species.png")
def species_chart(request: Request, days: int = 90, conn=Depends(get_conn)):
    settings: Settings = request.app.state.settings
    days = max(0, min(days, 36500))
    path = charts.species_png(conn, settings, days=days)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/media/{kind}/{name}")
def media(kind: str, name: str, settings: Settings = Depends(get_settings)):
    if kind not in {"processed", "thumbs"}:
        raise HTTPException(status_code=404)
    # Имя файла генерируем сами: 16 hex-символов и .jpg. Всё остальное — мимо.
    if not re.fullmatch(r"[a-f0-9]{16}\.jpg", name):
        raise HTTPException(status_code=404)
    base = settings.processed_dir if kind == "processed" else settings.thumbs_dir
    path = base / name
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.get("/export/detections.csv")
def export_csv(
    request: Request,
    camera: str = "",
    group: str = "",
    species: str = "",
    date_from: str = "",
    date_to: str = "",
    conn=Depends(get_conn),
):
    settings: Settings = request.app.state.settings
    filters = _filters(camera, group, species, date_from, date_to, get_tz(settings.timezone))
    rows = db.export_rows(conn, filters)

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(
        [
            "кадр",
            "камера",
            "время (UTC)",
            "класс",
            "класс (рус)",
            "группа",
            "уверенность",
            "x1",
            "y1",
            "x2",
            "y2",
            "автор",
            "лицензия",
            "источник",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                row["image_id"],
                row["camera_id"],
                row["taken_at"],
                row["class_name"],
                row["class_ru"],
                row["group_name"],
                f"{row['confidence']:.3f}",
                row["x1"],
                row["y1"],
                row["x2"],
                row["y2"],
                row["credit"] or "",
                row["license"] or "",
                row["source_url"] or "",
            ]
        )

    # BOM нужен, чтобы Excel не превращал кириллицу в кракозябры.
    data = "\ufeff" + buffer.getvalue()
    filename = f"detections-{datetime.now():%Y%m%d}.csv"
    return StreamingResponse(
        iter([data]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
