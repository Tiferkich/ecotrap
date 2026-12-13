"""Скачивание фото с iNaturalist по видам, которые знает COCO.

Смысл: для оценки нужны снимки, где вид известен заранее и независимо
от модели. iNaturalist даёт ещё и автора, лицензию и дату — всё это
складываем в manifest.csv рядом с картинками.

Пример:
    .venv\\Scripts\\python.exe scripts/fetch_inat.py --limit 30
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from pathlib import Path

import requests

API = "https://api.inaturalist.org/v1/observations"
UA = "ecotrap-practice/1.0 (student project)"
LICENSES = ("cc0", "cc-by", "cc-by-nc")

# taxon_id взяты из API iNaturalist и захардкожены, чтобы не искать их каждый раз.
SPECIES = {
    "bear": ("Ursus arctos", 41641),
    "bird": ("Aves", 3),
    "cat": ("Felis catus", 118552),
    "cow": ("Bos taurus", 74113),
    "dog": ("Canis familiaris", 47144),
    "elephant": ("Loxodonta africana", 43694),
    "giraffe": ("Giraffa camelopardalis", 42157),
    "horse": ("Equus caballus", 209233),
    "sheep": ("Ovis aries", 121578),
    "zebra": ("Equus quagga", 43335),
}

MANIFEST_FIELDS = [
    "filename",
    "class_name",
    "taxon",
    "obs_id",
    "source",
    "source_url",
    "credit",
    "license",
    "observed_on",
    "time_observed_at",
    "lat",
    "lon",
]

log = logging.getLogger("fetch_inat")


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    return session


def get_json(session: requests.Session, url: str, params: dict, attempts: int = 3) -> dict:
    for attempt in range(1, attempts + 1):
        try:
            response = session.get(url, params=params, timeout=30)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            if attempt == attempts:
                raise
            log.warning("запрос не прошёл (%s), попытка %s/%s", exc, attempt, attempts)
            time.sleep(2 * attempt)
    raise RuntimeError("unreachable")


def download(session: requests.Session, url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    with session.get(url, timeout=60, stream=True) as response:
        response.raise_for_status()
        with tmp.open("wb") as fh:
            for block in response.iter_content(1 << 15):
                fh.write(block)
    tmp.replace(target)


def pick_photo(observation: dict) -> dict | None:
    for photo in observation.get("photos", []):
        if photo.get("license_code") in LICENSES:
            return photo
    return None


def download_species(
    session: requests.Session,
    class_name: str,
    limit: int,
    out_dir: Path,
    sleep: float,
    months: str,
) -> list[dict]:
    taxon, taxon_id = SPECIES[class_name]
    rows: list[dict] = []
    page = 1

    while len(rows) < limit and page <= 5:
        payload = get_json(
            session,
            API,
            {
                "taxon_id": taxon_id,
                "photos": "true",
                "photo_license": ",".join(LICENSES),
                "quality_grade": "research",
                "per_page": min(100, max(limit, 30)),
                "page": page,
                "order_by": "observed_on",
                "order": "desc",
                # Зимой по медведю прилетают следы и помёт: зверь спит.
                # Поэтому по умолчанию берём тёплые месяцы.
                "month": months,
            },
        )
        observations = payload.get("results", [])
        if not observations:
            break

        for observation in observations:
            if len(rows) >= limit:
                break
            photo = pick_photo(observation)
            if photo is None:
                continue
            obs_id = observation["id"]
            filename = f"{obs_id}.jpg"
            target = out_dir / class_name / filename
            if not target.exists():
                url = photo["url"].replace("square", "large")
                try:
                    download(session, url, target)
                    time.sleep(0.15)
                except requests.RequestException as exc:
                    log.warning("не скачалось %s: %s", url, exc)
                    continue
            coordinates = (observation.get("geojson") or {}).get("coordinates") or [None, None]
            rows.append(
                {
                    "filename": filename,
                    "class_name": class_name,
                    "taxon": taxon,
                    "obs_id": obs_id,
                    "source": "iNaturalist",
                    "source_url": f"https://www.inaturalist.org/observations/{obs_id}",
                    "credit": (observation.get("user") or {}).get("login", ""),
                    "license": photo.get("license_code", ""),
                    "observed_on": observation.get("observed_on") or "",
                    "time_observed_at": observation.get("time_observed_at") or "",
                    "lat": coordinates[1] if len(coordinates) > 1 else "",
                    "lon": coordinates[0] if coordinates else "",
                }
            )
        page += 1
        time.sleep(sleep)

    log.info("%s: %s фото", class_name, len(rows))
    return rows


def write_manifest(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda row: (row["class_name"], int(row["obs_id"])))
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Фото iNaturalist для оценки модели")
    parser.add_argument("--species", default=",".join(SPECIES), help="через запятую")
    parser.add_argument("--limit", type=int, default=30, help="фото на вид")
    parser.add_argument("--months", default="5,6,7,8,9", help="месяцы наблюдений, через запятую")
    parser.add_argument("--out", default="data/raw/inat")
    parser.add_argument("--sleep", type=float, default=0.5, help="пауза между запросами к API")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    species = [item.strip() for item in args.species.split(",") if item.strip()]
    unknown = [item for item in species if item not in SPECIES]
    if unknown:
        log.error("неизвестные виды: %s. Доступно: %s", unknown, sorted(SPECIES))
        return 2

    out_dir = Path(args.out)
    session = build_session()
    rows: list[dict] = []
    for class_name in species:
        rows.extend(
            download_species(
                session, class_name, args.limit, out_dir, args.sleep, args.months
            )
        )

    write_manifest(rows, out_dir / "manifest.csv")
    print(f"готово: {len(rows)} записей, манифест {out_dir / 'manifest.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
