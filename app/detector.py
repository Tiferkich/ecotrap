"""Обёртка над YOLOv8.

Модель загружается лениво: тестам и страницам без инференса torch не нужен.
Инференс защищён локом — ultralytics не любит параллельные вызовы из потоков,
а FastAPI раскидывает синхронные эндпоинты по пулу.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent.parent / "data" / "cache"

# Классы COCO, которые нам интересны. Остальные ~65 отбрасываем сразу:
# телевизор в лесу — это шум, а не событие.
CLASS_RU = {
    "person": "человек",
    "bicycle": "велосипед",
    "car": "машина",
    "motorcycle": "мотоцикл",
    "truck": "грузовик",
    "bird": "птица",
    "cat": "кошка",
    "dog": "собака",
    "horse": "лошадь",
    "sheep": "овца",
    "cow": "корова",
    "elephant": "слон",
    "bear": "медведь",
    "zebra": "зебра",
    "giraffe": "жираф",
}

ANIMALS = frozenset(
    {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}
)
VEHICLES = frozenset({"bicycle", "car", "motorcycle", "truck"})
ALLOWED = frozenset(CLASS_RU)

GROUP_RU = {"animal": "животное", "person": "человек", "vehicle": "техника"}


def group_of(class_name: str) -> str:
    if class_name in ANIMALS:
        return "animal"
    if class_name in VEHICLES:
        return "vehicle"
    return "person"


class ModelNotReady(RuntimeError):
    """Веса не скачаны — приложение не должно молча отдавать пустые кадры."""


@dataclass(frozen=True)
class Detection:
    label: str          # английское имя класса COCO
    confidence: float
    box: tuple[int, int, int, int]  # x1, y1, x2, y2

    @property
    def label_ru(self) -> str:
        return CLASS_RU[self.label]

    @property
    def group(self) -> str:
        return group_of(self.label)

    def as_row(self) -> tuple[str, str, str, float, int, int, int, int]:
        """Формат строки для app.db.insert_detections."""
        return (self.label, self.label_ru, self.group, self.confidence, *self.box)


class Detector:
    def __init__(self, model_path: Path, confidence: float = 0.35,
                 iou: float = 0.45, imgsz: int = 640, device: str = "cpu",
                 config_dir: Path | None = None):
        self.model_path = Path(model_path)
        self.confidence = confidence
        self.iou = iou
        self.imgsz = imgsz
        self.device = device
        self.config_dir = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR
        self._model = None
        self._lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return self.model_path.exists()

    def _load(self):
        if self._model is not None:
            return self._model
        if not self.model_path.exists():
            raise ModelNotReady(
                f"нет весов {self.model_path}. Запустите scripts/setup.ps1 "
                f"или скачайте модель вручную в папку models/"
            )
        # Без этого ultralytics создаёт папку настроек в профиле пользователя.
        os.environ.setdefault("YOLO_CONFIG_DIR", str(self.config_dir / "ultralytics"))
        try:
            # Синхронизация настроек ходит в сеть при первом запуске.
            # В демо интернет не нужен, поэтому отключаем.
            from ultralytics import settings as ultra_settings

            ultra_settings.update({"sync": False})
        except Exception as exc:  # версия ultralytics может не иметь этой настройки
            log.debug("не удалось отключить sync ultralytics: %s", exc)

        from ultralytics import YOLO

        log.info("загружаю модель %s", self.model_path)
        self._model = YOLO(str(self.model_path))
        return self._model

    def predict(self, path: Path) -> list[Detection]:
        model = self._load()
        with self._lock:
            results = model.predict(
                source=str(path),
                conf=self.confidence,
                iou=self.iou,
                imgsz=self.imgsz,
                device=self.device,
                verbose=False,
            )
        if not results:
            return []

        result = results[0]
        boxes = getattr(result, "boxes", None)
        if boxes is None or len(boxes) == 0:
            return []

        height, width = result.orig_shape[:2]
        detections: list[Detection] = []
        names = result.names
        for xyxy, conf, cls_id in zip(
            boxes.xyxy.tolist(), boxes.conf.tolist(), boxes.cls.tolist(), strict=True
        ):
            label = str(names[int(cls_id)])
            if label not in ALLOWED:
                continue
            x1, y1, x2, y2 = (round(v) for v in xyxy)
            detections.append(
                Detection(
                    label=label,
                    confidence=float(conf),
                    box=(
                        max(0, x1),
                        max(0, y1),
                        min(width - 1, x2),
                        min(height - 1, y2),
                    ),
                )
            )
        detections.sort(key=lambda item: item.confidence, reverse=True)
        return detections
