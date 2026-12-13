"""Оценка модели на открытых фотографиях.

Рамок мы не размечали, поэтому mAP не считаем. Вместо этого — доля кадров,
на которых модель нашла ожидаемый вид (detection rate) при двух порогах
уверенности. Для вопроса «увидит ли система животное» этого достаточно,
а честно назвать метрику своим именем важнее, чем нарисовать mAP.

Запуск:
    .venv\\Scripts\\python.exe scripts/evaluate.py
"""
from __future__ import annotations

import argparse
import csv
import logging
import shutil
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from app import ingest  # noqa: E402
from app.config import Settings  # noqa: E402
from app.detector import CLASS_RU, Detection, Detector  # noqa: E402

log = logging.getLogger("evaluate")

CONF_HIGH = 0.35
CONF_LOW = 0.25
FAILURES_TO_SAVE = 5
VEHICLE_LABELS = {"car", "truck", "motorcycle", "bicycle"}


def result_row(
    path: Path,
    expected: str,
    detections: list[Detection],
    seconds: float,
    entry: dict[str, str] | None = None,
) -> dict:
    entry = entry or {}
    expected_dets = [d for d in detections if d.label == expected]
    best = max((d.confidence for d in expected_dets), default=0.0)
    top = max(detections, key=lambda d: d.confidence) if detections else None
    return {
        "filename": path.name,
        "path": str(path),
        "class_name": expected,
        "class_ru": CLASS_RU.get(expected, expected),
        "found_035": int(best >= CONF_HIGH),
        "found_025": int(best >= CONF_LOW),
        "best_conf": round(best, 3),
        "top_label": top.label if top else "",
        "top_conf": round(top.confidence, 3) if top else 0.0,
        "n_detections": len(detections),
        "seconds": round(seconds, 3),
        "credit": entry.get("credit", ""),
        "license": entry.get("license", ""),
        "source_url": entry.get("source_url", ""),
    }


def evaluate_inat(detector: Detector, raw_dir: Path) -> tuple[list[dict], float]:
    folder = raw_dir / "inat"
    manifest = ingest.read_manifest(folder / "manifest.csv")
    rows: list[dict] = []
    started = time.perf_counter()

    for class_dir in sorted(path for path in folder.iterdir() if path.is_dir()):
        files = ingest.iter_images(class_dir)
        log.info("%s: %s фото", class_dir.name, len(files))
        for path in files:
            clock = time.perf_counter()
            detections = detector.predict(path)
            elapsed = time.perf_counter() - clock
            rows.append(
                result_row(path, class_dir.name, detections, elapsed, manifest.get(path.name))
            )
    return rows, time.perf_counter() - started


def aggregate(rows: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[row["class_name"]].append(row)

    stats = []
    for class_name, items in sorted(grouped.items()):
        total = len(items)
        found = [row for row in items if row["found_035"]]
        stats.append(
            {
                "class_name": class_name,
                "class_ru": CLASS_RU.get(class_name, class_name),
                "n": total,
                "found_035": sum(row["found_035"] for row in items) / total,
                "found_025": sum(row["found_025"] for row in items) / total,
                "mean_conf": statistics.mean(row["best_conf"] for row in found) if found else 0.0,
                "top1": sum(row["top_label"] == class_name for row in items) / total,
                "empty": sum(row["n_detections"] == 0 for row in items) / total,
            }
        )
    return stats


def evaluate_commons(detector: Detector, folder: Path, expected: set[str]) -> list[dict]:
    rows: list[dict] = []
    for path in ingest.iter_images(folder):
        detections = detector.predict(path)
        best = max(
            (d.confidence for d in detections if d.label in expected),
            default=0.0,
        )
        top = max(detections, key=lambda d: d.confidence) if detections else None
        rows.append(
            {
                "filename": path.name,
                "found": int(best >= CONF_HIGH),
                "best_conf": round(best, 3),
                "top_label": top.label if top else "",
                "labels": ", ".join(f"{d.label}:{d.confidence:.2f}" for d in detections[:4]),
            }
        )
    return rows


def traps_rows(detector: Detector, folder: Path) -> list[dict]:
    rows = []
    for path in ingest.iter_images(folder):
        detections = detector.predict(path)
        rows.append(
            {
                "filename": path.name,
                "labels": ", ".join(f"{d.label}:{d.confidence:.2f}" for d in detections) or "—",
                "n": len(detections),
            }
        )
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "filename",
        "class_name",
        "found_035",
        "found_025",
        "best_conf",
        "top_label",
        "top_conf",
        "n_detections",
        "seconds",
        "credit",
        "license",
        "source_url",
    ]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def species_chart(stats: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    labels = [row["class_ru"] for row in stats]
    high = [row["found_035"] * 100 for row in stats]
    low = [row["found_025"] * 100 for row in stats]

    fig, axis = plt.subplots(figsize=(8.6, 4.2), dpi=130)
    positions = range(len(labels))
    axis.bar(
        [p - 0.19 for p in positions], high, width=0.38,
        label=f"conf ≥ {CONF_HIGH}", color="#3f7f5c",
    )
    axis.bar(
        [p + 0.19 for p in positions], low, width=0.38,
        label=f"conf ≥ {CONF_LOW}", color="#9ecdb2",
    )
    axis.set_xticks(list(positions), labels, rotation=20, ha="right")
    axis.set_ylabel("доля кадров, где вид найден, %")
    axis.set_ylim(0, 100)
    axis.grid(axis="y", color="#d9d9d9", linewidth=0.8)
    axis.set_axisbelow(True)
    for side in ("top", "right"):
        axis.spines[side].set_visible(False)
    axis.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def pick_failures(rows: list[dict], count: int) -> list[dict]:
    failed = [row for row in rows if not row["found_025"]]
    failed.sort(key=lambda row: (row["best_conf"], row["class_name"]))
    picked: list[dict] = []
    for class_name in sorted({row["class_name"] for row in failed}):
        for row in failed:
            if row["class_name"] == class_name and len(picked) < count:
                picked.append(row)
                break
    for row in failed:
        if len(picked) >= count:
            break
        if row not in picked:
            picked.append(row)
    return picked[:count]


def save_failures(rows: list[dict], out_dir: Path) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    picked = pick_failures(rows, FAILURES_TO_SAVE)
    saved = []
    for row in picked:
        source = Path(row["path"])
        if not source.exists():
            continue
        shutil.copy2(source, out_dir / source.name)
        saved.append(row)
    return saved


def pct(value: float) -> str:
    return f"{value * 100:.0f}%"


def write_report(
    path: Path,
    rows: list[dict],
    stats: list[dict],
    total_seconds: float,
    person: list[dict],
    vehicle: list[dict],
    traps: list[dict],
    failures: list[dict],
) -> None:
    overall = sum(row["found_035"] for row in rows) / len(rows)
    overall_low = sum(row["found_025"] for row in rows) / len(rows)
    mean_seconds = statistics.mean(row["seconds"] for row in rows)
    best = max(stats, key=lambda row: row["found_035"])
    worst = min(stats, key=lambda row: row["found_035"])
    person_hits = sum(row["found"] for row in person)
    vehicle_hits = sum(row["found"] for row in vehicle)

    lines: list[str] = []
    lines.append("# Оценка модели на открытых фотографиях\n")
    lines.append("## Что проверяли\n")
    lines.append(
        "Модель YOLOv8n (COCO) должна находить животных, людей и технику на снимках, "
        "которые она раньше не видела. Рамки мы не размечали, поэтому mAP не считаем: "
        "вместо него — доля кадров, где ожидаемый класс найден (detection rate). "
        f"Основной порог — {CONF_HIGH}, дополнительно смотрим {CONF_LOW}, чтобы понять, "
        "сколько находится «на грани».\n"
    )
    lines.append("## Выборка\n")
    lines.append(
        f"Фото iNaturalist: {len(rows)} снимков, по 30 на вид, research grade, "
        "лицензии CC0/CC-BY/CC-BY-NC, месяцы май–сентябрь. Вид известен из наблюдения, "
        "модель его не видела. Это обычные любительские снимки, а не кадры фотоловушек: "
        "дневные, часто с близкого расстояния. Реальные фотоловушки снимают ночью, "
        "с ИК-подсветкой и с другой дистанции, поэтому цифры ниже — оптимистичная оценка.\n"
    )
    lines.append("## Результаты по видам\n")
    lines.append(
        "| Вид | Фото | Найдено ≥ 0.35 | Найдено ≥ 0.25 "
        "| Средняя уверенность | Топ-1 верный | Пустых кадров |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for row in stats:
        lines.append(
            f"| {row['class_ru']} | {row['n']} | {pct(row['found_035'])} "
            f"| {pct(row['found_025'])} | {row['mean_conf']:.2f} "
            f"| {pct(row['top1'])} | {pct(row['empty'])} |"
        )
    lines.append(
        f"| **всего** | **{len(rows)}** | **{pct(overall)}** "
        f"| **{pct(overall_low)}** | — | — | — |\n"
    )

    lines.append("## Люди и техника\n")
    lines.append(
        f"Люди ({len(person)} свободных фото с Wikimedia Commons): человек найден на "
        f"{person_hits} из {len(person)} кадров "
        f"({pct(person_hits / len(person)) if person else '—'}). "
        f"Машины на лесных дорогах: найдены на {vehicle_hits} из {len(vehicle)} кадров "
        f"({pct(vehicle_hits / len(vehicle)) if vehicle else '—'}). "
        "Именно на этом правиле и строится алерт «человек в охраняемой зоне», "
        "поэтому ложные пропуски здесь дороже, чем лишние срабатывания.\n"
    )

    lines.append("## Настоящие кадры фотоловушек\n")
    lines.append(
        "Небольшой качественный прогон по категории Camera traps в Commons. "
        "Выборка ручная и маленькая, это иллюстрация, а не метрика.\n"
    )
    lines.append("| Файл | Что нашла модель |")
    lines.append("|---|---|")
    for row in traps:
        lines.append(f"| {row['filename']} | {row['labels']} |")
    lines.append("")

    lines.append("## Ошибки\n")
    lines.append(
        "Пять самых тяжёлых промахов сложены в `reports/failures/`, авторство и лицензии — "
        "в `reports/failures/credits.md`.\n"
    )
    for row in failures:
        top = f"{row['top_label']}:{row['top_conf']:.2f}" if row["top_label"] else "ничего"
        lines.append(
            f"- `{row['filename']}` — ожидали «{row['class_ru']}», "
            f"лучшая уверенность по классу {row['best_conf']:.2f}, "
            f"самый уверенный ответ модели: {top}."
        )
    lines.append("")

    lines.append("## Что из этого следует\n")
    lines.append(
        f"Лучше всего модель справляется с «{best['class_ru']}» ({pct(best['found_035'])} кадров), "
        f"хуже всего — с «{worst['class_ru']}» ({pct(worst['found_035'])}). "
        f"Среднее время инференса — {mean_seconds * 1000:.0f} мс на кадр на CPU, "
        f"вся выборка обработана за {total_seconds:.0f} с.\n"
    )
    lines.append(
        "Ограничения, которые не спрятать за цифрами:\n"
        "- COCO знает 10 видов животных. Лось, косуля, волк и кабан в этот список не входят — "
        "для них нужна дообученная модель.\n"
        "- Выборка по 30 снимков на вид даёт погрешность в несколько процентных пунктов, "
        "а iNaturalist смещён в сторону дневных и близких снимков.\n"
        "- Ночные и ИК-кадры, ради которых фотоловушки и ставят, здесь почти не представлены.\n"
    )
    lines.append(
        "Дальше по-хорошему нужно дообучение на датасете камер-ловушек (Snapshot Serengeti, "
        "LILA, WCS) и отдельная оценка на ночных кадрах. Это выходит за рамки прототипа, "
        "но без этого в реальную эксплуатацию модель не пойдёт.\n"
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def write_failure_credits(rows: list[dict], path: Path) -> None:
    lines = ["# Атрибуция кадров из reports/failures\n"]
    for row in rows:
        lines.append(f"## {row['filename']}\n")
        lines.append(f"- вид: {row['class_ru']}")
        lines.append(f"- автор: {row['credit'] or 'не указан'}")
        lines.append(f"- лицензия: {row['license'] or 'не указана'}")
        if row["source_url"]:
            lines.append(f"- источник: {row['source_url']}")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Оценка YOLOv8n на iNaturalist")
    parser.add_argument("--out", default="reports")
    parser.add_argument("--limit", type=int, default=0, help="ограничить число фото на вид")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    settings = Settings.load()
    raw_dir = settings.raw_dir
    if not (raw_dir / "inat").is_dir():
        print("нет data/raw/inat — сначала запустите scripts/fetch_inat.py")
        return 2

    out_dir = Path(args.out)
    detector = Detector(
        settings.model.weights_path,
        confidence=CONF_LOW,
        iou=settings.model.iou,
        imgsz=settings.model.imgsz,
        device=settings.model.device,
    )

    started = time.perf_counter()
    rows, _ = evaluate_inat(detector, raw_dir)
    if args.limit:
        rows = rows[: args.limit]
    total_seconds = time.perf_counter() - started
    stats = aggregate(rows)
    log.info("фото: %s, время: %.0f с", len(rows), total_seconds)

    person = evaluate_commons(detector, raw_dir / "commons" / "person", {"person"})
    vehicle = evaluate_commons(detector, raw_dir / "commons" / "vehicle", VEHICLE_LABELS)
    traps = traps_rows(detector, raw_dir / "commons" / "traps")

    failures = save_failures(rows, out_dir / "failures")
    write_csv(rows, out_dir / "eval_results.csv")
    species_chart(stats, out_dir / "eval_by_species.png")
    write_report(
        out_dir / "eval_report.md", rows, stats, total_seconds, person, vehicle, traps, failures
    )
    write_failure_credits(failures, out_dir / "failures" / "credits.md")

    overall = sum(row["found_035"] for row in rows) / len(rows)
    print(f"обработано {len(rows)} фото за {total_seconds:.0f} с")
    print(f"доля срабатываний при conf >= {CONF_HIGH}: {overall * 100:.1f}%")
    print(f"отчёт: {out_dir / 'eval_report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
