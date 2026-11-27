import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl
from fastapi import HTTPException
from app.config import settings

INIT_DATA_MAX_AGE = 24 * 60 * 60  # секунд

def verify_telegram_init_data(init_data: str) -> dict:
    if not init_data:
        raise HTTPException(status_code=401, detail="Missing initData")

    parsed_data = dict(parse_qsl(init_data))
    received_hash = parsed_data.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Missing hash")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed_data.items()))
    secret_key = hmac.new(b"WebAppData", settings.BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=403, detail="Invalid Telegram signature")

    # Подпись не истекает сама, поэтому старый initData отклоняем по auth_date
    try:
        auth_date = int(parsed_data["auth_date"])
    except (KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Missing auth_date")
    if time.time() - auth_date > INIT_DATA_MAX_AGE:
        raise HTTPException(status_code=401, detail="initData expired")

    try:
        user = json.loads(parsed_data["user"])
    except (KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Missing user")
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise HTTPException(status_code=401, detail="Missing user")
    return user
