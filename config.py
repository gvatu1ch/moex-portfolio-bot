"""Загрузка настроек из переменных окружения.

Токен бота и прочие секреты хранятся только в .env и не попадают в исходный код.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Корень проекта — папка, где лежит этот файл.
BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")


def _as_bool(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "да"}


BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "portfolio.db")))
# На Render задаётся DATABASE_URL. Локально база остаётся SQLite.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
# На некоторых Windows-машинах корпоративный прокси подменяет сертификат.
# Тогда проверка SSL к iss.moex.com падает — можно выставить MOEX_SSL_VERIFY=false.
MOEX_SSL_VERIFY = _as_bool(os.getenv("MOEX_SSL_VERIFY"), default=True)
TAX_RATE = float(os.getenv("TAX_RATE", "0.13"))
MOEX_BASE_URL = os.getenv("MOEX_BASE_URL", "https://iss.moex.com").rstrip("/")
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "20"))
PORT = int(os.getenv("PORT", "8080"))
# Render сам выставляет RENDER_EXTERNAL_URL. Локально переменной нет — бот работает через polling.
WEBHOOK_BASE = (os.getenv("WEBHOOK_BASE") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "/webhook")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
