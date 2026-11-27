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
