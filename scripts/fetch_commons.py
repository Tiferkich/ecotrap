"""Свободные фото с Wikimedia Commons.

Нужны для двух вещей:
- реальные кадры с фотоловушек (категория Camera traps) — качественная проверка;
- люди и машины в лесу — чтобы правило «человек в охраняемой зоне» можно было
  показать на настоящих снимках, а не на синтетике.

Пример:
    .venv\\Scripts\\python.exe scripts/fetch_commons.py --mode person --limit 15
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

API = "https://commons.wikimedia.org/w/api.php"
UA = "ecotrap-practice/1.0 (student project; https://github.com/)"
MANIFEST_FIELDS = [
    "filename",
    "mode",
    "title",
    "source",
    "source_url",
    "credit",
    "license",
    "observed_on",
    "time_observed_at",
]

log = logging.getLogger("fetch_commons")


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    return session


def strip_html(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", text).strip()


def safe_name(title: str, suffix: str) -> str:
    stem = title.removeprefix("File:").rsplit(".", 1)[0]
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_")[:60]
    digest = hashlib.md5(title.encode("utf-8")).hexdigest()[:6]
    return f"{cleaned or 'file'}_{digest}{suffix}"


def parse_meta_date(raw: str) -> tuple[str, str]:
    """Дата съёмки из метаданных Commons.

    Таймзона в этих полях не указана, поэтому считаем время UTC. Для наших
    целей (порядок кадров и час суток) сдвиг на пару часов не критичен.
    """
    text = strip_html(raw).replace("Z", "").strip()
    candidate = text[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(candidate, fmt)
        except ValueError:
            continue
        return parsed.strftime("%Y-%m-%d"), parsed.isoformat()
    return "", ""


def query(session: requests.Session, mode: str, limit: int) -> list[dict]:
    params = {
        "action": "query",
        "format": "json",
        "prop": "imageinfo",
        # timestamp — время загрузки файла, нужен как запасной вариант даты.
        "iiprop": "url|size|mime|extmetadata|timestamp",
        "iiurlwidth": "1600",
    }
    if mode == "traps":
        params.update(
            {
                "generator": "categorymembers",
                "gcmtitle": "Category:Camera traps",
                "gcmtype": "file",
                "gcmlimit": str(min(limit * 3, 100)),
            }
        )
    elif mode == "person":
        params.update(
            {
                "generator": "search",
                "gsrsearch": "hiker forest trail person",
                "gsrnamespace": "6",
                "gsrlimit": str(min(limit * 4, 100)),
            }
        )
    elif mode == "vehicle":
        params.update(
            {
                "generator": "search",
                "gsrsearch": "car forest road",
                "gsrnamespace": "6",
                "gsrlimit": str(min(limit * 4, 100)),
            }
        )
    else:
        raise ValueError(f"неизвестный режим {mode}")

    for attempt in range(1, 4):
        try:
            response = session.get(API, params=params, timeout=40)
            response.raise_for_status()
            return list((response.json().get("query") or {}).get("pages", {}).values())
        except requests.RequestException as exc:
            if attempt == 3:
                raise
            log.warning("Commons не ответил (%s), попытка %s/3", exc, attempt)
            time.sleep(2 * attempt)
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description="Фото Wikimedia Commons")
    parser.add_argument("--mode", choices=["traps", "person", "vehicle"], required=True)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    out_dir = Path(args.out or f"data/raw/commons/{args.mode}")
    out_dir.mkdir(parents=True, exist_ok=True)

    session = build_session()
    pages = sorted(query(session, args.mode, args.limit), key=lambda page: page.get("title", ""))
    rows: list[dict] = []
    for page in pages:
        if len(rows) >= args.limit:
            break
        info = (page.get("imageinfo") or [{}])[0]
        mime = info.get("mime", "")
        width = info.get("width") or 0
        if mime not in ("image/jpeg", "image/png"):
            continue
        if width < 600:
            continue

        url = info.get("thumburl") or info.get("url")
        if not url:
            continue
        suffix = ".png" if mime == "image/png" else ".jpg"
        filename = safe_name(page["title"], suffix)
        target = out_dir / filename
        if not target.exists():
            try:
                with session.get(url, timeout=60, stream=True) as response:
                    response.raise_for_status()
                    with target.open("wb") as fh:
                        for block in response.iter_content(1 << 15):
                            fh.write(block)
                time.sleep(0.3)
            except requests.RequestException as exc:
                log.warning("не скачалось %s: %s", url, exc)
                target.unlink(missing_ok=True)
                continue

        meta = info.get("extmetadata") or {}
        raw_date = (meta.get("DateTimeOriginal") or {}).get("value") or (
            (meta.get("DateTime") or {}).get("value") or ""
        )
        observed_on, time_observed = parse_meta_date(raw_date)
        if not observed_on:
            # Даты съёмки нет — берём хотя бы дату загрузки файла. Это не время
            # кадра, поэтому часы не подставляем, только день.
            upload = str(info.get("timestamp") or "")
            if len(upload) >= 10:
                observed_on, time_observed = upload[:10], ""
        rows.append(
            {
                "filename": filename,
                "mode": args.mode,
                "title": page.get("title", ""),
                "source": "Wikimedia Commons",
                "source_url": info.get("descriptionurl", ""),
                "credit": strip_html((meta.get("Artist") or {}).get("value", "")),
                "license": strip_html((meta.get("LicenseShortName") or {}).get("value", "")),
                "observed_on": observed_on,
                "time_observed_at": time_observed,
            }
        )
        log.info("%s (%s)", filename, rows[-1]["license"])

    with (out_dir / "manifest.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: row["filename"]))
    print(f"готово: {len(rows)} файлов в {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
