import hashlib
import hmac
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

# Настройки должны быть заданы до импорта app.* (Settings() читается при импорте)
TEST_BOT_TOKEN = "123456:TEST-TOKEN-for-pytest"
os.environ["BOT_TOKEN"] = TEST_BOT_TOKEN
os.environ["WEBAPP_URL"] = "https://example.test"
os.environ.setdefault("DB_PATH", ":memory:")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def make_init_data(fields: dict, token: str = TEST_BOT_TOKEN) -> str:
    """Подписывает initData так же, как это делает Telegram."""
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    signed = dict(fields)
    signed["hash"] = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(signed)


def default_fields(**overrides) -> dict:
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": 42, "first_name": "Test"}),
    }
    fields.update(overrides)
    return {k: v for k, v in fields.items() if v is not None}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    from app.config import settings

    path = str(tmp_path / "alerts.db")
    monkeypatch.setattr(settings, "DB_PATH", path)
    return path
