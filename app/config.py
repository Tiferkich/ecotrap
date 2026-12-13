"""Настройки приложения: config/settings.yaml и config/cameras.yaml.

Пути всегда считаем от корня проекта, иначе приложение ломается при запуске
из другой рабочей папки (например, из IDE).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"

log = logging.getLogger(__name__)

VALID_ZONES = {"protected", "buffer", "open"}


class ConfigError(ValueError):
    """Конфиг не читается или в нём некорректные значения."""


def load_yaml(path: Path) -> dict[str, Any]:
    """Читает YAML-словарь. Пустой файл трактуем как пустой словарь."""
    if not path.exists():
        log.warning("нет файла %s — беру значения по умолчанию", path)
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: не разобрать YAML — {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: ожидался словарь на верхнем уровне")
    return data


def _resolve(value: Any, default: Path) -> Path:
    if not value:
        return default
    path = Path(str(value))
    return path if path.is_absolute() else BASE_DIR / path


@dataclass(frozen=True)
class ModelConfig:
    name: str = "yolov8n.pt"
    confidence: float = 0.35
    iou: float = 0.45
    imgsz: int = 640
    device: str = "cpu"
    max_side: int = 2048

    def __post_init__(self) -> None:
        if not 0 < self.confidence < 1:
            raise ConfigError("model.confidence должен быть между 0 и 1")
        if not 0 < self.iou <= 1:
            raise ConfigError("model.iou должен быть между 0 и 1")
        if self.imgsz < 320 or self.imgsz % 32:
            raise ConfigError("model.imgsz должен быть >= 320 и кратен 32")
        if self.max_side < 640:
            raise ConfigError("model.max_side должен быть не меньше 640")

    @property
    def weights_path(self) -> Path:
        return BASE_DIR / "models" / self.name


@dataclass(frozen=True)
class Settings:
    title: str = "Фотоловушка"
    timezone: str = "Europe/Moscow"
    upload_limit_mb: int = 25
    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: Path = field(default_factory=lambda: BASE_DIR / "data")
    db_path: Path = field(default_factory=lambda: BASE_DIR / "data" / "ecotrap.db")
    cameras_path: Path = field(default_factory=lambda: CONFIG_DIR / "cameras.yaml")
    rules_path: Path = field(default_factory=lambda: CONFIG_DIR / "rules.yaml")
    model: ModelConfig = field(default_factory=ModelConfig)

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.raw_dir,
            self.processed_dir,
            self.thumbs_dir,
            self.cache_dir,
            self.uploads_dir,
            self.db_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        raw = load_yaml(path or CONFIG_DIR / "settings.yaml")
        app = raw.get("app") or {}
        model = raw.get("model") or {}
        storage = raw.get("storage") or {}

        data_dir = _resolve(storage.get("data_dir"), BASE_DIR / "data")
        db_path = _resolve(storage.get("db_path"), data_dir / "ecotrap.db")

        try:
            upload_limit = int(app.get("upload_limit_mb", 25))
            port = int(app.get("port", 8000))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"app.upload_limit_mb и app.port должны быть числами: {exc}") from exc

        if upload_limit <= 0:
            raise ConfigError("app.upload_limit_mb должен быть больше нуля")
        if not 0 < port < 65536:
            raise ConfigError("app.port вне диапазона 1..65535")

        return cls(
            title=str(app.get("title", cls.title)),
            timezone=str(app.get("timezone", cls.timezone)),
            upload_limit_mb=upload_limit,
            host=str(app.get("host", cls.host)),
            port=port,
            data_dir=data_dir,
            db_path=db_path,
            cameras_path=_resolve(storage.get("cameras"), CONFIG_DIR / "cameras.yaml"),
            rules_path=_resolve(storage.get("rules"), CONFIG_DIR / "rules.yaml"),
            model=ModelConfig(
                name=str(model.get("name", "yolov8n.pt")),
                confidence=float(model.get("confidence", 0.35)),
                iou=float(model.get("iou", 0.45)),
                imgsz=int(model.get("imgsz", 640)),
                device=str(model.get("device", "cpu")),
                max_side=int(model.get("max_side", 2048)),
            ),
        )


def load_cameras(path: Path) -> list[dict[str, Any]]:
    """Список камер из YAML. Битые записи роняют запуск, а не тихо игнорируются."""
    raw = load_yaml(path)
    items = raw.get("cameras") or []
    if not isinstance(items, list):
        raise ConfigError(f"{path.name}: cameras должен быть списком")

    cameras: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ConfigError(f"{path.name}: камера #{index} должна быть словарём")
        camera_id = str(item.get("id") or "").strip()
        if not camera_id:
            raise ConfigError(f"{path.name}: у камеры #{index} нет id")
        zone = str(item.get("zone", "open")).strip().lower()
        if zone not in VALID_ZONES:
            raise ConfigError(
                f"{path.name}: у камеры {camera_id} зона '{zone}', допустимо: {sorted(VALID_ZONES)}"
            )
        cameras.append(
            {
                "id": camera_id,
                "name": str(item.get("name") or camera_id),
                "lat": float(item.get("lat", 0.0)),
                "lon": float(item.get("lon", 0.0)),
                "zone": zone,
                "active": 1 if item.get("active", True) else 0,
            }
        )
    return cameras
