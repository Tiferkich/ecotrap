"""Ручной прогон правил по накопленной истории.

Пример:
    .venv\\Scripts\\python.exe scripts/check_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402
from app.config import Settings  # noqa: E402
from app.rules import check_aggregate, load_rules  # noqa: E402
from app.timestamps import get_tz  # noqa: E402


def main() -> int:
    settings = Settings.load()
    rules = load_rules(settings.rules_path)
    with db.open_db(settings.db_path) as conn:
        created = check_aggregate(conn, rules, get_tz(settings.timezone))

    if not created:
        print("новых алертов нет")
        return 0
    print(f"добавлено алертов: {len(created)}")
    for alert in created:
        print(f"  [{alert['severity']}] {alert['rule']}: {alert['message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
