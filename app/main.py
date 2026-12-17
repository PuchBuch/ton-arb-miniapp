import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from typing import Literal
import aiohttp
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.config import settings, setup_logging
from app.bot import bot, dp
from app.database import (
    MAX_ALERTS_PER_USER,
    add_alert,
    add_spread_alert,
    delete_alert,
    delete_spread_alert,
    get_user_alerts,
    get_user_spread_alerts,
    init_db,
)
from app.security import verify_telegram_init_data
from app.services.prices import (
    ALERT_COINS,
    ALL_COINS,
    DEX_SUPPORTED_COINS,
    build_swap_coffee_transactions,
    calculate_full_arbitrage,
    coin_label,
    fetch_cex_prices,
    shutdown_dedust_tasks,
)
from app.services.alerts import (
    persist_latest_prices,
    process_price_alerts,
    process_spread_alerts,
    restore_price_history,
)

logger = logging.getLogger(__name__)

_http_session: aiohttp.ClientSession | None = None

def _log_task_failure(name: str):
    def _done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Фоновая задача %s завершилась с ошибкой", name, exc_info=exc)
    return _done

async def background_worker(session: aiohttp.ClientSession | None = None):
    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession()
    tick = 0
    try:
        while True:
            try:
                cex = await fetch_cex_prices(session)
                await process_price_alerts(bot, cex)
                await persist_latest_prices()
                if tick % 4 == 0:
                    await process_spread_alerts(bot, session)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Alerts worker error")
            tick += 1
            await asyncio.sleep(15)
    finally:
        if owns_session:
            await session.close()

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _http_session
    setup_logging()  # уровень из LOG_LEVEL, по умолчанию INFO
    await init_db()
    await restore_price_history()
    _http_session = aiohttp.ClientSession()
    worker_task = asyncio.create_task(background_worker(_http_session))
    worker_task.add_done_callback(_log_task_failure("background_worker"))
    bot_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    bot_task.add_done_callback(_log_task_failure("bot_polling"))
    try:
        yield
    finally:
        worker_task.cancel()
        bot_task.cancel()
        await asyncio.gather(worker_task, bot_task, return_exceptions=True)
        await shutdown_dedust_tasks()
        await _http_session.close()
        _http_session = None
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

class CreateSpreadAlertBody(BaseModel):
    coin: str
    min_pct: float = Field(ge=0.1, le=50, allow_inf_nan=False)
    volume: float = Field(ge=50, le=1_000_000, allow_inf_nan=False)

    @field_validator("coin")
    @classmethod
    def coin_supported(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in ALL_COINS:
            raise ValueError(f"coin must be one of: {', '.join(ALL_COINS)}")
        return v

class PrepareSwapBody(BaseModel):
    coin: str
    direction: Literal["buy", "sell"] = "buy"
    amount: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    sender_address: str = Field(min_length=10, max_length=128)
    slippage: float = Field(default=0.01, ge=0.001, le=0.5, allow_inf_nan=False)

    @field_validator("coin")
    @classmethod
    def coin_supported(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in DEX_SUPPORTED_COINS:
            raise ValueError(f"coin must be one of: {', '.join(DEX_SUPPORTED_COINS)}")
        return v

    @field_validator("sender_address")
    @classmethod
    def strip_sender(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 10:
            raise ValueError("Invalid sender_address")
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

def with_reserves_age(payload: dict, now: float) -> dict:
    """Ответ клиенту: dedust_reserves_at (unix-время) → dedust_reserves_age (секунды на момент ответа).

    Считается при каждом ответе, поэтому для кэшированного расчёта возраст тоже растёт.
    None — у строки нет данных DeDust или их свежесть неизвестна.
    """
    rows = []
    for row in payload["spreads"]:
        row = dict(row)
        reserves_at = row.pop("dedust_reserves_at", None)
        if row.get("type") == "ton_dex":
            row["dedust_reserves_age"] = max(0, round(now - reserves_at)) if reserves_at else None
        rows.append(row)
    return {**payload, "spreads": rows}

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
        return with_reserves_age(cached[1], time.time())

    # Один расчёт на объём: параллельные запросы ждут его, а не дублируют
    lock = _spreads_locks.setdefault(key, asyncio.Lock())
    async with lock:
        cached = _spreads_cache.get(key)
        if cached and time.monotonic() - cached[0] < SPREADS_TTL:
            return with_reserves_age(cached[1], time.time())
        if _http_session is not None and not _http_session.closed:
            spreads = await calculate_full_arbitrage(_http_session, volume_usdt=float(key))
        else:
            async with aiohttp.ClientSession() as session:
                spreads = await calculate_full_arbitrage(session, volume_usdt=float(key))
        payload = {
            "spreads": spreads,
            "volume": key,
            # момент расчёта (UTC); из кэша отдаётся тот же — клиент видит возраст данных
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        _spreads_cache[key] = (time.monotonic(), payload)
        return with_reserves_age(payload, time.time())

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

@app.get("/api/spread-alerts")
async def api_list_spread_alerts(x_telegram_init_data: str = Header(default="")):
    user = verify_telegram_init_data(x_telegram_init_data)
    alerts = await get_user_spread_alerts(user["id"])
    return {"alerts": [{**a, "coin_label": coin_label(a["coin"])} for a in alerts]}

@app.post("/api/spread-alerts")
async def api_create_spread_alert(body: CreateSpreadAlertBody, x_telegram_init_data: str = Header(default="")):
    user = verify_telegram_init_data(x_telegram_init_data)
    if not await add_spread_alert(user["id"], body.coin, body.min_pct, body.volume):
        raise HTTPException(
            status_code=409,
            detail=f"Не больше {MAX_ALERTS_PER_USER} правил на пользователя",
        )
    return {"status": "ok"}

@app.delete("/api/spread-alerts/{alert_id}")
async def api_delete_spread_alert(alert_id: int, x_telegram_init_data: str = Header(default="")):
    user = verify_telegram_init_data(x_telegram_init_data)
    await delete_spread_alert(alert_id, user["id"])
    return {"status": "ok"}

@app.post("/api/swap/prepare")
async def api_prepare_swap(body: PrepareSwapBody, x_telegram_init_data: str = Header(default="")):
    verify_telegram_init_data(x_telegram_init_data)
    offer_coin = "USDT" if body.direction == "buy" else body.coin
    ask_coin = body.coin if body.direction == "buy" else "USDT"
    if _http_session is not None and not _http_session.closed:
        result = await build_swap_coffee_transactions(
            _http_session, offer_coin, ask_coin, body.amount, body.sender_address, body.slippage
        )
    else:
        async with aiohttp.ClientSession() as session:
            result = await build_swap_coffee_transactions(
                session, offer_coin, ask_coin, body.amount, body.sender_address, body.slippage
            )
    if not result:
        raise HTTPException(status_code=502, detail="Не удалось построить маршрут свапа")
    return result
