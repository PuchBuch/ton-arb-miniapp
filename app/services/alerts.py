import time
from collections import deque
from typing import Dict
from aiogram import Bot
from aiogram.types import WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton
from app.config import settings
from app.database import get_all_alerts, update_last_alert
from app.services.prices import ALL_COINS

price_history: Dict[str, deque] = {coin: deque(maxlen=720) for coin in ALL_COINS}

async def process_price_alerts(bot: Bot, cex_prices: dict):
    now = time.time()
    bybit = {coin: q["last"] for coin, q in cex_prices.get("bybit", {}).items()}

    for coin, current_price in bybit.items():
        if coin in price_history:
            price_history[coin].append((now, current_price))

    alerts = await get_all_alerts()
    for alert in alerts:
        coin = alert["coin"]
        current_price = bybit.get(coin)
        if not current_price or coin not in price_history:
            continue

        if now - alert["last_alert"] < 900:
            continue

        target_ts = now - (alert["mins"] * 60)
        past_candidates = [p for ts, p in price_history[coin] if abs(ts - target_ts) <= 20]
        if not past_candidates:
            continue

        past_price = past_candidates[0]
        change_pct = ((current_price - past_price) / past_price) * 100

        if abs(change_pct) >= alert["pct"]:
            await update_last_alert(alert["id"], now)
            icon = "🚀" if change_pct > 0 else "🔻"
            text = (
                f"{icon} <b>Резкое движение {coin}: {change_pct:+.2f}%</b> за {alert['mins']} мин\n"
                f"Курс: ${past_price:.5f} → <b>${current_price:.5f}</b>\n\n"
                f"Откройте Mini App, чтобы проверить арбитражный спред."
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="📊 Открыть калькулятор", web_app=WebAppInfo(url=settings.WEBAPP_URL))
            ]])
            try:
                await bot.send_message(chat_id=alert["chat_id"], text=text, parse_mode="HTML", reply_markup=kb)
            except Exception as e:
                print(f"Alert send error: {e}")
