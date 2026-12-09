"""Воркер алертов: выбор источника цен (Bybit, запасной OKX)."""
import asyncio

import pytest

import app.services.alerts as A


def quote(last):
    return {"last": last, "bid": last, "ask": last}


def test_bybit_preferred_okx_fallback():
    prices = A.pick_prices({
        "bybit": {"NOT": quote(0.0003)},
        "okx": {"NOT": quote(0.00031), "TON": quote(1.5)},
    })
    assert prices["NOT"] == (0.0003, "bybit")
    assert prices["TON"] == (1.5, "okx")


def test_okx_only_when_bybit_down():
    prices = A.pick_prices({"bybit": {}, "okx": {"BTC": quote(60000)}})
    assert prices == {"BTC": (60000, "okx")}


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


@pytest.fixture
def alerts_env(monkeypatch):
    rules = [{"id": 1, "chat_id": 10, "coin": "TON", "pct": 1.0, "mins": 5, "last_alert": 0}]
    updated = []

    async def get_all():
        return rules

    async def update(alert_id, ts):
        updated.append(alert_id)

    monkeypatch.setattr(A, "get_all_alerts", get_all)
    monkeypatch.setattr(A, "update_last_alert", update)
    monkeypatch.setattr(A, "price_history", {c: A.deque(maxlen=720) for c in A.ALL_COINS})
    return rules, updated


def seed(coin, price, source, minutes_ago):
    A.price_history[coin].append((A.time.time() - minutes_ago * 60, price, source))


def test_alert_fires_from_okx_fallback(alerts_env):
    seed("TON", 1.00, "okx", 5)
    bot = FakeBot()
    asyncio.run(A.process_price_alerts(bot, {"bybit": {}, "okx": {"TON": quote(1.05)}}))
    assert [chat for chat, _ in bot.sent] == [10]
    assert "+5.00%" in bot.sent[0][1]


def test_no_false_alert_when_source_switches(alerts_env):
    # 5 мин назад цена была с OKX, сейчас с Bybit (на 2 % выше) — не сравниваем разные биржи
    seed("TON", 1.00, "okx", 5)
    bot = FakeBot()
    asyncio.run(A.process_price_alerts(bot, {"bybit": {"TON": quote(1.02)}, "okx": {"TON": quote(1.00)}}))
    assert bot.sent == []


# ---------- TelegramForbiddenError ----------

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

from app.database import add_alert, get_all_alerts, get_user_alerts, init_db


class BlockedBot(FakeBot):
    """Чат 10 заблокировал бота, остальные доступны."""

    async def send_message(self, chat_id, text, **kwargs):
        if chat_id == 10:
            raise TelegramForbiddenError(
                method=SendMessage(chat_id=chat_id, text=text),
                message="Forbidden: bot was blocked by the user",
            )
        await super().send_message(chat_id, text, **kwargs)


def test_forbidden_deletes_rules_of_that_chat(db_path, monkeypatch):
    monkeypatch.setattr(A, "price_history", {c: A.deque(maxlen=720) for c in A.ALL_COINS})

    async def scenario():
        await init_db()
        for chat in (10, 10, 20):
            await add_alert(chat, "TON", 1.0, 5)
        seed("TON", 1.00, "bybit", 5)
        bot = BlockedBot()
        monkeypatch.setattr(A, "get_all_alerts", get_all_alerts)
        await A.process_price_alerts(bot, {"bybit": {"TON": quote(1.05)}})
        return bot, await get_user_alerts(10), await get_user_alerts(20)

    bot, blocked_rules, other_rules = asyncio.run(scenario())
    assert blocked_rules == []           # оба правила заблокировавшего чата удалены
    assert len(other_rules) == 1         # чужие правила не тронуты
    assert [chat for chat, _ in bot.sent] == [20]


def test_other_send_errors_keep_rules(alerts_env, monkeypatch):
    deleted = []

    async def fake_delete(chat_id):
        deleted.append(chat_id)
        return 0

    monkeypatch.setattr(A, "delete_user_alerts", fake_delete)

    class FlakyBot(FakeBot):
        async def send_message(self, chat_id, text, **kwargs):
            raise RuntimeError("network down")

    seed("TON", 1.00, "bybit", 5)
    asyncio.run(A.process_price_alerts(FlakyBot(), {"bybit": {"TON": quote(1.05)}}))
    assert deleted == []
    assert alerts_env[1] == []  # cooldown не ставится, если отправка не удалась


def test_picks_closest_historical_point(alerts_env):
    now = A.time.time()
    # Обе точки в окне ±20 с от target_ts (5 мин назад), но 1.00 ближе к target_ts
    A.price_history["TON"].append((now - 315, 0.90, "bybit"))
    A.price_history["TON"].append((now - 301, 1.00, "bybit"))
    bot = FakeBot()
    asyncio.run(A.process_price_alerts(bot, {"bybit": {"TON": quote(1.05)}}))
    assert "+5.00%" in bot.sent[0][1]


def test_price_history_persists_across_restart(db_path, monkeypatch):
    monkeypatch.setattr(A, "price_history", {c: A.deque(maxlen=720) for c in A.ALL_COINS})
    monkeypatch.setattr(A, "_last_persisted_ts", {})

    async def scenario():
        await init_db()
        seed("TON", 1.5, "bybit", 10)
        await A.persist_latest_prices()
        # Повторный вызов без новых точек не дублирует запись
        await A.persist_latest_prices()
        A.price_history["TON"].clear()
        await A.restore_price_history()
        return list(A.price_history["TON"])

    restored = asyncio.run(scenario())
    assert len(restored) == 1
    assert restored[0][1:] == (1.5, "bybit")
