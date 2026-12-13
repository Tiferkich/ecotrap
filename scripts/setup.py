"""Установка окружения и весов модели.

Запускать системным Python, из корня проекта:
    python scripts\\setup.py

Почему не setup.ps1: на Windows по умолчанию политика выполнения запрещает
запуск скриптов, и пользователь упирается в ошибку ещё до начала работы.
Python-скрипт этой проблемы лишён.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
WEIGHTS = ROOT / "models" / "yolov8n.pt"
WEIGHTS_URL = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov8n.pt"


def run(cmd: list[str]) -> None:
    print("+", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)


def create_env() -> None:
    if VENV_PYTHON.exists():
        print("виртуальное окружение уже есть")
        return

    if shutil.which("uv"):
        run(["uv", "venv", ".venv", "--python", "3.12"])
        return

    print("uv не найден, использую venv + pip (это медленнее)")
    run([sys.executable, "-m", "venv", ".venv"])


def install_deps() -> None:
    if shutil.which("uv"):
        run(["uv", "pip", "install", "--python", str(VENV_PYTHON), "-r", "requirements.txt"])
    else:
        run([str(VENV_PYTHON), "-m", "pip", "install", "--upgrade", "pip"])
        run([str(VENV_PYTHON), "-m", "pip", "install", "-r", "requirements.txt"])


def download_weights() -> None:
    if WEIGHTS.exists():
        print(f"веса уже на месте: {WEIGHTS.name}")
        return
    print("скачиваю yolov8n.pt (~6.5 МБ)")
    WEIGHTS.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(WEIGHTS_URL, WEIGHTS)


def create_dirs() -> None:
    for relative in ("data/uploads", "data/processed", "data/thumbs", "data/cache"):
        (ROOT / relative).mkdir(parents=True, exist_ok=True)


def main() -> int:
    # Проверка нужна для тех, кто запускает setup системным Python: на 3.10
    # зависимости просто не поставятся, и лучше сказать об этом заранее.
    if sys.version_info < (3, 11):  # noqa: UP036
        print("нужен Python 3.11 или новее")
        return 2

    print("корень проекта:", ROOT)
    create_env()
    install_deps()
    create_dirs()
    download_weights()

    print(
        "\nготово. Дальше:\n"
        "  .venv\\Scripts\\python.exe scripts\\fetch_inat.py --limit 30\n"
        "  .venv\\Scripts\\python.exe scripts\\fetch_commons.py --mode person --limit 15\n"
        "  .venv\\Scripts\\python.exe scripts\\seed_demo.py\n"
        "  .venv\\Scripts\\python.exe -m app\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
