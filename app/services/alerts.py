import logging
import math
import time
from collections import deque
from typing import Dict
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton
from app.config import settings
from app.database import (
    delete_user_alerts,
    delete_user_spread_alerts,
    get_all_alerts,
    get_all_spread_alerts,
    load_price_points,
    save_price_points,
    update_last_alert,
    update_last_spread_alert,
)
from app.services.prices import ALL_COINS, calculate_full_arbitrage, coin_label

logger = logging.getLogger(__name__)

HISTORY_WINDOW_S = 180 * 60

# coin -> deque[(ts, price, source)]
price_history: Dict[str, deque] = {coin: deque(maxlen=720) for coin in ALL_COINS}
_last_persisted_ts: Dict[str, float] = {}

def _fmt_price(price: float) -> str:
    return f"{price:.5f}" if price >= 0.01 else f"{price:.7f}"

async def restore_price_history() -> None:
    """Восстанавливает накопленную историю цен из БД после рестарта."""
    min_ts = time.time() - HISTORY_WINDOW_S
    rows = await load_price_points(min_ts)
    for coin in price_history:
        price_history[coin].clear()
        _last_persisted_ts.pop(coin, None)
    for coin, ts, price, source in rows:
        if coin in price_history:
            price_history[coin].append((ts, price, source))
            _last_persisted_ts[coin] = ts

async def persist_latest_prices() -> None:
    """Сохраняет новые точки истории цен в БД и чистит устаревшие."""
    now = time.time()
    points = [
        (coin, *hist[-1])
        for coin, hist in price_history.items()
        if hist and hist[-1][0] > _last_persisted_ts.get(coin, 0.0)
    ]
    if points:
        await save_price_points(points, now - HISTORY_WINDOW_S)
        for coin, ts, _, _ in points:
            _last_persisted_ts[coin] = ts

def pick_prices(cex_prices: dict) -> dict:
    """{coin: (price, source)}: Bybit, а если монеты там нет — OKX как запасной источник."""
    prices = {}
    for source in ("okx", "bybit"):  # bybit последним — он перезаписывает okx
        for coin, quote in cex_prices.get(source, {}).items():
            if quote and quote.get("last"):
                prices[coin] = (quote["last"], source)
    return prices

async def process_price_alerts(bot: Bot, cex_prices: dict):
    now = time.time()
    prices = pick_prices(cex_prices)

    for coin, (price, source) in prices.items():
        if coin in price_history:
            price_history[coin].append((now, price, source))

    alerts = await get_all_alerts()
    blocked_chats = set()  # правила этих чатов уже удалены в этом проходе
    for alert in alerts:
        if alert["chat_id"] in blocked_chats:
            continue
        coin = alert["coin"]
        current_price, current_source = prices.get(coin, (None, None))
        if not current_price or coin not in price_history:
            continue

        if now - alert["last_alert"] < 900:
            continue

        target_ts = now - (alert["mins"] * 60)
        # сравниваем только с ценами того же источника и берём ближайшую по времени точку
        past_candidates = [
            (abs(ts - target_ts), p) for ts, p, src in price_history[coin]
            if src == current_source and abs(ts - target_ts) <= 20
        ]
        if not past_candidates:
            continue

        _, past_price = min(past_candidates, key=lambda item: item[0])
        change_pct = ((current_price - past_price) / past_price) * 100

        if abs(change_pct) >= alert["pct"]:
            icon = "🚀" if change_pct > 0 else "🔻"
            text = (
                f"{icon} <b>Резкое движение {coin_label(coin)}: {change_pct:+.2f}%</b> за {alert['mins']} мин\n"
                f"Курс: ${_fmt_price(past_price)} → <b>${_fmt_price(current_price)}</b>\n\n"
                f"Откройте Mini App, чтобы проверить арбитражный спред."
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="📊 Открыть калькулятор", web_app=WebAppInfo(url=settings.WEBAPP_URL))
            ]])
            try:
                await bot.send_message(chat_id=alert["chat_id"], text=text, parse_mode="HTML", reply_markup=kb)
                await update_last_alert(alert["id"], now)
            except TelegramForbiddenError:
                # бот заблокирован / пользователь удалён — правила этого чата больше не нужны
                removed = await delete_user_alerts(alert["chat_id"])
                blocked_chats.add(alert["chat_id"])
                logger.info("chat %s недоступен (Forbidden), удалено правил: %d", alert["chat_id"], removed)
            except Exception:
                logger.exception("Alert send error for chat %s", alert["chat_id"])

def _bucket_volume(volume: float) -> int:
    return max(50, math.floor(volume / 50 + 0.5) * 50)

async def process_spread_alerts(bot: Bot, session, calc_fn=calculate_full_arbitrage):
    """Проверяет алерты на чистый арбитражный спред; не делает лишних запросов без активных правил."""
    alerts = await get_all_spread_alerts()
    if not alerts:
        return
    now = time.time()
    due = [a for a in alerts if now - a["last_alert"] >= 900]
    if not due:
        return

    buckets = sorted({_bucket_volume(a["volume"]) for a in due})
    spreads_by_volume: dict[int, dict[str, dict]] = {}
    for vol in buckets:
        try:
            rows = await calc_fn(session, volume_usdt=float(vol))
            spreads_by_volume[vol] = {r["coin"]: r for r in rows if "coin" in r}
        except Exception:
            logger.exception("Spread alerts calculation error for volume %s", vol)

    blocked_chats = set()
    for alert in due:
        if alert["chat_id"] in blocked_chats:
            continue
        vol_bucket = _bucket_volume(alert["volume"])
        row = spreads_by_volume.get(vol_bucket, {}).get(alert["coin"])
        if not row:
            continue

        candidates = []
        for idx in (1, 2, 3):
            pct = row.get(f"route{idx}_pct")
            label = row.get(f"route{idx}_label")
            usdt = row.get(f"route{idx}_usdt")
            suspended = row.get(f"route{idx}_suspended", False)
            if label and pct is not None and not suspended:
                candidates.append((pct, usdt, label))
        if not candidates:
            continue

        best_pct, best_usdt, best_label = max(candidates, key=lambda c: c[0])
        if best_pct < alert["min_pct"]:
            continue

        text = (
            f"⚖️ <b>Арбитражный спред {coin_label(alert['coin'])}: {best_pct:+.2f}%</b>\n"
            f"Маршрут: <b>{best_label}</b>\n"
            f"Профит: <b>{best_usdt:+.2f} $</b> при объёме {vol_bucket} USDT\n\n"
            f"Откройте Mini App, чтобы перепроверить стакан и выполнить сделку."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📊 Открыть калькулятор", web_app=WebAppInfo(url=settings.WEBAPP_URL))
        ]])
        try:
            await bot.send_message(chat_id=alert["chat_id"], text=text, parse_mode="HTML", reply_markup=kb)
            await update_last_spread_alert(alert["id"], now)
        except TelegramForbiddenError:
            await delete_user_alerts(alert["chat_id"])
            removed = await delete_user_spread_alerts(alert["chat_id"])
            blocked_chats.add(alert["chat_id"])
            logger.info("chat %s недоступен (Forbidden), удалено спред-правил: %d", alert["chat_id"], removed)
        except Exception:
            logger.exception("Spread alert send error for chat %s", alert["chat_id"])
