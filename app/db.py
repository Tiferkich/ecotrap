"""SQLite: схема и запросы.

ORM тут не нужен: таблиц четыре, запросы простые, а sqlite3 из стандартной
библиотеки не тянет зависимостей. Время везде храним строкой UTC в формате
ISO 8601 — так оно и сортируется, и сравнивается без магии.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS cameras (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    lat REAL,
    lon REAL,
    zone TEXT NOT NULL DEFAULT 'open',
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id TEXT NOT NULL REFERENCES cameras(id),
    sha1 TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    thumb TEXT,
    taken_at TEXT NOT NULL,
    time_source TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    n_detections INTEGER NOT NULL DEFAULT 0,
    source TEXT,
    credit TEXT,
    license TEXT,
    source_url TEXT,
    processed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_images_taken ON images(taken_at);
CREATE INDEX IF NOT EXISTS idx_images_camera ON images(camera_id);

CREATE TABLE IF NOT EXISTS detections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    class_name TEXT NOT NULL,
    class_ru TEXT NOT NULL,
    group_name TEXT NOT NULL,
    confidence REAL NOT NULL,
    x1 INTEGER NOT NULL,
    y1 INTEGER NOT NULL,
    x2 INTEGER NOT NULL,
    y2 INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_detections_image ON detections(image_id);
CREATE INDEX IF NOT EXISTS idx_detections_class ON detections(class_name);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule TEXT NOT NULL,
    severity TEXT NOT NULL,
    camera_id TEXT,
    image_id INTEGER,
    message TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    acknowledged INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_at);
CREATE INDEX IF NOT EXISTS idx_alerts_fingerprint ON alerts(fingerprint, created_at);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: FastAPI выполняет синхронные зависимости и
    # обработчики в пуле потоков, и поток может смениться между ними.
    # Соединение одно на запрос, поэтому гонок это не создаёт.
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def open_db(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()
    finally:
        conn.close()


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


# --- камеры -----------------------------------------------------------------

def upsert_camera(
    conn: sqlite3.Connection,
    camera_id: str,
    name: str,
    lat: float | None,
    lon: float | None,
    zone: str,
    active: int = 1,
) -> None:
    conn.execute(
        """
        INSERT INTO cameras (id, name, lat, lon, zone, active)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            lat = excluded.lat,
            lon = excluded.lon,
            zone = excluded.zone,
            active = excluded.active
        """,
        (camera_id, name, lat, lon, zone, active),
    )


def get_camera(conn: sqlite3.Connection, camera_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
    return dict(row) if row else None


def list_cameras(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM cameras ORDER BY name").fetchall()
    return [dict(row) for row in rows]


def camera_stats(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Сколько кадров и детекций пришло с каждой камеры, когда последний раз."""
    rows = conn.execute(
        """
        SELECT i.camera_id,
               COUNT(*) AS images,
               COALESCE(SUM(i.n_detections), 0) AS detections,
               MAX(i.taken_at) AS last_taken_at
        FROM images i
        GROUP BY i.camera_id
        """
    ).fetchall()
    return {row["camera_id"]: dict(row) for row in rows}


# --- кадры и детекции -------------------------------------------------------

def image_exists(conn: sqlite3.Connection, sha1: str) -> bool:
    return conn.execute("SELECT 1 FROM images WHERE sha1 = ?", (sha1,)).fetchone() is not None


def insert_image(
    conn: sqlite3.Connection,
    *,
    camera_id: str,
    sha1: str,
    path: str,
    thumb: str | None,
    taken_at: str,
    time_source: str,
    width: int,
    height: int,
    n_detections: int,
    processed_at: str,
    source: str | None = None,
    credit: str | None = None,
    license: str | None = None,
    source_url: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO images (camera_id, sha1, path, thumb, taken_at, time_source,
                            width, height, n_detections, source, credit, license,
                            source_url, processed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            camera_id,
            sha1,
            path,
            thumb,
            taken_at,
            time_source,
            width,
            height,
            n_detections,
            source,
            credit,
            license,
            source_url,
            processed_at,
        ),
    )
    return int(cur.lastrowid)


def insert_detections(
    conn: sqlite3.Connection,
    image_id: int,
    rows: list[tuple[str, str, str, float, int, int, int, int]],
) -> None:
    """rows: (class_name, class_ru, group_name, confidence, x1, y1, x2, y2)."""
    if not rows:
        return
    conn.executemany(
        """
        INSERT INTO detections (image_id, class_name, class_ru, group_name,
                                confidence, x1, y1, x2, y2)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [(image_id, *row) for row in rows],
    )


@dataclass(frozen=True)
class ImageFilter:
    camera_id: str | None = None
    group: str | None = None
    class_name: str | None = None
    date_from: str | None = None  # ISO UTC, включительно
    date_to: str | None = None    # ISO UTC, не включительно


def _filter_sql(filters: ImageFilter) -> tuple[str, list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if filters.camera_id:
        where.append("i.camera_id = ?")
        params.append(filters.camera_id)
    if filters.date_from:
        where.append("i.taken_at >= ?")
        params.append(filters.date_from)
    if filters.date_to:
        where.append("i.taken_at < ?")
        params.append(filters.date_to)
    if filters.group:
        where.append(
            "EXISTS (SELECT 1 FROM detections d WHERE d.image_id = i.id AND d.group_name = ?)"
        )
        params.append(filters.group)
    if filters.class_name:
        where.append(
            "EXISTS (SELECT 1 FROM detections d WHERE d.image_id = i.id AND d.class_name = ?)"
        )
        params.append(filters.class_name)
    return ("WHERE " + " AND ".join(where)) if where else "", params


def query_images(
    conn: sqlite3.Connection,
    filters: ImageFilter,
    page: int = 1,
    per_page: int = 24,
) -> tuple[list[dict[str, Any]], int]:
    where_sql, params = _filter_sql(filters)
    total = conn.execute(f"SELECT COUNT(*) FROM images i {where_sql}", params).fetchone()[0]

    offset = max(page - 1, 0) * per_page
    rows = conn.execute(
        f"""
        SELECT i.id, i.camera_id, i.taken_at, i.thumb, i.n_detections, i.time_source,
               c.name AS camera_name,
               (SELECT d.class_ru FROM detections d WHERE d.image_id = i.id
                ORDER BY d.confidence DESC LIMIT 1) AS top_class_ru,
               (SELECT d.class_name FROM detections d WHERE d.image_id = i.id
                ORDER BY d.confidence DESC LIMIT 1) AS top_class,
               (SELECT d.group_name FROM detections d WHERE d.image_id = i.id
                ORDER BY d.confidence DESC LIMIT 1) AS top_group,
               (SELECT d.confidence FROM detections d WHERE d.image_id = i.id
                ORDER BY d.confidence DESC LIMIT 1) AS top_confidence
        FROM images i
        LEFT JOIN cameras c ON c.id = i.camera_id
        {where_sql}
        ORDER BY i.taken_at DESC, i.id DESC
        LIMIT ? OFFSET ?
        """,
        [*params, per_page, offset],
    ).fetchall()
    return [dict(row) for row in rows], int(total)


def get_image(conn: sqlite3.Connection, image_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT i.*, c.name AS camera_name, c.zone AS camera_zone
        FROM images i
        LEFT JOIN cameras c ON c.id = i.camera_id
        WHERE i.id = ?
        """,
        (image_id,),
    ).fetchone()
    return dict(row) if row else None


def get_detections(conn: sqlite3.Connection, image_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM detections WHERE image_id = ? ORDER BY confidence DESC",
        (image_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def summary(conn: sqlite3.Connection, since_iso: str) -> dict[str, int]:
    def scalar(sql: str, params: tuple[Any, ...] = ()) -> int:
        return int(conn.execute(sql, params).fetchone()[0])

    return {
        "images": scalar("SELECT COUNT(*) FROM images WHERE taken_at >= ?", (since_iso,)),
        "empty": scalar(
            "SELECT COUNT(*) FROM images WHERE taken_at >= ? AND n_detections = 0",
            (since_iso,),
        ),
        "animals": scalar(
            """
            SELECT COUNT(*) FROM detections d JOIN images i ON i.id = d.image_id
            WHERE i.taken_at >= ? AND d.group_name = 'animal'
            """,
            (since_iso,),
        ),
        "people_vehicles": scalar(
            """
            SELECT COUNT(*) FROM detections d JOIN images i ON i.id = d.image_id
            WHERE i.taken_at >= ? AND d.group_name IN ('person', 'vehicle')
            """,
            (since_iso,),
        ),
        "species": scalar(
            """
            SELECT COUNT(DISTINCT d.class_name) FROM detections d
            JOIN images i ON i.id = d.image_id
            WHERE i.taken_at >= ? AND d.group_name = 'animal'
            """,
            (since_iso,),
        ),
        "open_alerts": scalar("SELECT COUNT(*) FROM alerts WHERE acknowledged = 0"),
    }


def detections_window(
    conn: sqlite3.Connection,
    start_iso: str,
    end_iso: str,
    camera_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = """
        SELECT d.class_name, d.group_name, i.taken_at, i.camera_id
        FROM detections d JOIN images i ON i.id = d.image_id
        WHERE i.taken_at >= ? AND i.taken_at < ?
    """
    params: list[Any] = [start_iso, end_iso]
    if camera_id:
        sql += " AND i.camera_id = ?"
        params.append(camera_id)
    rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def species_counts(
    conn: sqlite3.Connection, since_iso: str, limit: int = 8
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT d.class_name, d.class_ru, COUNT(*) AS n
        FROM detections d JOIN images i ON i.id = d.image_id
        WHERE i.taken_at >= ? AND d.group_name = 'animal'
        GROUP BY d.class_name
        ORDER BY n DESC, d.class_name
        LIMIT ?
        """,
        (since_iso, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def distinct_species(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Виды, которые уже встречались в базе — для фильтра на странице кадров."""
    rows = conn.execute(
        """
        SELECT DISTINCT class_name, class_ru
        FROM detections
        WHERE group_name = 'animal'
        ORDER BY class_ru
        """
    ).fetchall()
    return [dict(row) for row in rows]


def last_detection_at(
    conn: sqlite3.Connection,
    class_name: str,
    camera_id: str | None = None,
    before_iso: str | None = None,
) -> str | None:
    sql = """
        SELECT MAX(i.taken_at) FROM detections d
        JOIN images i ON i.id = d.image_id
        WHERE d.class_name = ?
    """
    params: list[Any] = [class_name]
    if camera_id:
        sql += " AND i.camera_id = ?"
        params.append(camera_id)
    if before_iso:
        sql += " AND i.taken_at < ?"
        params.append(before_iso)
    return conn.execute(sql, params).fetchone()[0]


def class_seen_since(
    conn: sqlite3.Connection,
    class_name: str,
    camera_id: str,
    since_iso: str,
    exclude_image_id: int | None = None,
) -> bool:
    """Был ли класс на камере после since_iso. Свой кадр можно исключить."""
    sql = """
        SELECT 1 FROM detections d JOIN images i ON i.id = d.image_id
        WHERE d.class_name = ? AND i.camera_id = ? AND i.taken_at >= ?
    """
    params: list[Any] = [class_name, camera_id, since_iso]
    if exclude_image_id is not None:
        sql += " AND i.id != ?"
        params.append(exclude_image_id)
    sql += " LIMIT 1"
    return conn.execute(sql, params).fetchone() is not None


def camera_last_seen(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT camera_id, MAX(taken_at) AS last_taken_at FROM images GROUP BY camera_id"
    ).fetchall()
    return {row["camera_id"]: row["last_taken_at"] for row in rows}


def export_rows(conn: sqlite3.Connection, filters: ImageFilter) -> list[dict[str, Any]]:
    where_sql, params = _filter_sql(filters)
    rows = conn.execute(
        f"""
        SELECT i.id AS image_id, i.camera_id, i.taken_at, i.time_source,
               d.class_name, d.class_ru, d.group_name, d.confidence,
               d.x1, d.y1, d.x2, d.y2, i.credit, i.license, i.source_url
        FROM images i
        JOIN detections d ON d.image_id = i.id
        {where_sql}
        ORDER BY i.taken_at DESC, d.confidence DESC
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows]


# --- алерты -----------------------------------------------------------------

def insert_alert(
    conn: sqlite3.Connection,
    *,
    rule: str,
    severity: str,
    camera_id: str | None,
    image_id: int | None,
    message: str,
    fingerprint: str,
    created_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO alerts (rule, severity, camera_id, image_id, message,
                           fingerprint, created_at, acknowledged)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (rule, severity, camera_id, image_id, message, fingerprint, created_at),
    )
    return int(cur.lastrowid)


def last_alert_at(conn: sqlite3.Connection, fingerprint: str) -> str | None:
    return conn.execute(
        "SELECT MAX(created_at) FROM alerts WHERE fingerprint = ?", (fingerprint,)
    ).fetchone()[0]


def list_alerts(
    conn: sqlite3.Connection,
    status: str = "active",
    limit: int = 100,
    since: str | None = None,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: list[Any] = []
    if status == "active":
        conditions.append("a.acknowledged = 0")
    if since:
        conditions.append("a.created_at >= ?")
        params.append(since)

    sql = """
        SELECT a.*, c.name AS camera_name
        FROM alerts a
        LEFT JOIN cameras c ON c.id = a.camera_id
    """
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY a.created_at DESC, a.id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def alerts_for_image(conn: sqlite3.Connection, image_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM alerts WHERE image_id = ? ORDER BY created_at DESC", (image_id,)
    ).fetchall()
    return [dict(row) for row in rows]


def ack_alert(conn: sqlite3.Connection, alert_id: int) -> None:
    conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))


def ack_all(conn: sqlite3.Connection) -> int:
    cur = conn.execute("UPDATE alerts SET acknowledged = 1 WHERE acknowledged = 0")
    return int(cur.rowcount)


def alert_counts(conn: sqlite3.Connection) -> dict[str, int]:
    open_count = conn.execute("SELECT COUNT(*) FROM alerts WHERE acknowledged = 0").fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    return {"open": int(open_count), "total": int(total)}
