import logging
import time
from collections import deque
from typing import Dict
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton
from app.config import settings
from app.database import delete_user_alerts, get_all_alerts, update_last_alert
from app.services.prices import ALL_COINS, coin_label

logger = logging.getLogger(__name__)

# coin -> deque[(ts, price, source)]
price_history: Dict[str, deque] = {coin: deque(maxlen=720) for coin in ALL_COINS}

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
        # сравниваем только с ценами того же источника: Bybit и OKX расходятся на доли процента
        past_candidates = [
            p for ts, p, src in price_history[coin]
            if src == current_source and abs(ts - target_ts) <= 20
        ]
        if not past_candidates:
            continue

        past_price = past_candidates[0]
        change_pct = ((current_price - past_price) / past_price) * 100

        if abs(change_pct) >= alert["pct"]:
            await update_last_alert(alert["id"], now)
            icon = "🚀" if change_pct > 0 else "🔻"
            text = (
                f"{icon} <b>Резкое движение {coin_label(coin)}: {change_pct:+.2f}%</b> за {alert['mins']} мин\n"
                f"Курс: ${past_price:.5f} → <b>${current_price:.5f}</b>\n\n"
                f"Откройте Mini App, чтобы проверить арбитражный спред."
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="📊 Открыть калькулятор", web_app=WebAppInfo(url=settings.WEBAPP_URL))
            ]])
            try:
                await bot.send_message(chat_id=alert["chat_id"], text=text, parse_mode="HTML", reply_markup=kb)
            except TelegramForbiddenError:
                # бот заблокирован / пользователь удалён — правила этого чата больше не нужны
                removed = await delete_user_alerts(alert["chat_id"])
                blocked_chats.add(alert["chat_id"])
                logger.info("chat %s недоступен (Forbidden), удалено правил: %d", alert["chat_id"], removed)
            except Exception:
                logger.exception("Alert send error for chat %s", alert["chat_id"])
