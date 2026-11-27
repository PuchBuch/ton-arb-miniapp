import asyncio
import math
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager
import aiohttp
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.bot import bot, dp
from app.database import init_db, add_alert, get_user_alerts, delete_alert, MAX_ALERTS_PER_USER
from app.security import verify_telegram_init_data
from app.services.prices import ALERT_COINS, coin_label, fetch_cex_prices, calculate_full_arbitrage
from app.services.alerts import process_price_alerts

async def background_worker():
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                cex = await fetch_cex_prices(session)
                await process_price_alerts(bot, cex)
            except Exception as e:
                print(f"Worker error: {e}")
            await asyncio.sleep(15)

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    worker_task = asyncio.create_task(background_worker())
    bot_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    yield
    worker_task.cancel()
    bot_task.cancel()
    await bot.session.close()

app = FastAPI(lifespan=lifespan)

class CreateAlertBody(BaseModel):
    coin: str
    pct: float = Field(ge=0.1, le=50, allow_inf_nan=False)
    # история цен хранит 180 мин (720 точек × 15 с), больше окно не проверить
    mins: int = Field(ge=1, le=180)

    @field_validator("coin")
    @classmethod
    def coin_supported(cls, v: str) -> str:
        v = v.strip().upper()
        # только монеты с ценой на CEX: по остальным (X) алерт никогда бы не сработал
        if v not in ALERT_COINS:
            raise ValueError(f"coin must be one of: {', '.join(ALERT_COINS)}")
        return v

@app.get("/", response_class=HTMLResponse)
async def serve_index():
    with open("static/index.html", "r", encoding="utf-8") as f:
        html = f.read()
    return html.replace("__BOT_USERNAME__", settings.BOT_USERNAME)

# Манифест и иконку загружают кошельки со своих доменов — нужен CORS
PUBLIC_CORS = {"Access-Control-Allow-Origin": "*"}

@app.get("/tonconnect-manifest.json")
async def serve_tonconnect_manifest():
    base_url = settings.WEBAPP_URL.rstrip("/")
    return JSONResponse({
        "url": base_url,
        "name": "TON Wallet Arbitrage & Alerts",
        "iconUrl": f"{base_url}/static/icon.png",
    }, headers=PUBLIC_CORS)

@app.get("/static/icon.png")
async def serve_icon():
    return FileResponse("static/icon.png", media_type="image/png", headers=PUBLIC_CORS)

SPREADS_TTL = 20.0
VOLUME_STEP = 50
# объём → (time.monotonic() расчёта, готовый ответ)
_spreads_cache: dict[int, tuple[float, dict]] = {}
_spreads_locks: dict[int, asyncio.Lock] = {}

def cache_volume(volume: float) -> int:
    """Объём для расчёта и ключа кэша: ближайшее кратное 50 USDT (половина — вверх), минимум 50."""
    return max(VOLUME_STEP, math.floor(volume / VOLUME_STEP + 0.5) * VOLUME_STEP)

def _prune_spreads_cache(now: float) -> None:
    # volume — произвольное число, поэтому истёкшие ключи удаляем, чтобы кэш не рос бесконечно
    for key in [k for k, (ts, _) in _spreads_cache.items() if now - ts >= SPREADS_TTL]:
        _spreads_cache.pop(key, None)
        lock = _spreads_locks.get(key)
        if lock is not None and not lock.locked():
            _spreads_locks.pop(key, None)

@app.get("/api/spreads")
async def api_spreads(volume: float = 1000.0, x_telegram_init_data: str = Header(default="")):
    verify_telegram_init_data(x_telegram_init_data)
    if not (0 < volume <= 1_000_000):  # `not` ловит и NaN
        raise HTTPException(status_code=400, detail="Invalid volume")

    # Округление до 50 USDT: близкие объёмы делят один расчёт и одну запись кэша
    key = cache_volume(volume)
    now = time.monotonic()
    _prune_spreads_cache(now)
    cached = _spreads_cache.get(key)
    if cached and now - cached[0] < SPREADS_TTL:
        return cached[1]

    # Один расчёт на объём: параллельные запросы ждут его, а не дублируют
    lock = _spreads_locks.setdefault(key, asyncio.Lock())
    async with lock:
        cached = _spreads_cache.get(key)
        if cached and time.monotonic() - cached[0] < SPREADS_TTL:
            return cached[1]
        async with aiohttp.ClientSession() as session:
            spreads = await calculate_full_arbitrage(session, volume_usdt=float(key))
        payload = {
            "spreads": spreads,
            "volume": key,
            # момент расчёта (UTC); из кэша отдаётся тот же — клиент видит возраст данных
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        _spreads_cache[key] = (time.monotonic(), payload)
        return payload

@app.get("/api/alerts")
async def api_list_alerts(x_telegram_init_data: str = Header(default="")):
    user = verify_telegram_init_data(x_telegram_init_data)
    alerts = await get_user_alerts(user["id"])
    return {"alerts": [{**a, "coin_label": coin_label(a["coin"])} for a in alerts]}

@app.post("/api/alerts")
async def api_create_alert(body: CreateAlertBody, x_telegram_init_data: str = Header(default="")):
    user = verify_telegram_init_data(x_telegram_init_data)
    if not await add_alert(user["id"], body.coin, body.pct, body.mins):
        raise HTTPException(
            status_code=409,
            detail=f"Не больше {MAX_ALERTS_PER_USER} правил на пользователя",
        )
    return {"status": "ok"}

@app.delete("/api/alerts/{alert_id}")
async def api_delete_alert(alert_id: int, x_telegram_init_data: str = Header(default="")):
    user = verify_telegram_init_data(x_telegram_init_data)
    await delete_alert(alert_id, user["id"])
    return {"status": "ok"}
