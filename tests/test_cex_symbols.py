"""Тикеры CEX: TON торгуется на Bybit/OKX как GRAM."""
import asyncio

import app.services.prices as P


class FakeResp:
    def __init__(self, payload):
        self.payload = payload

    async def json(self):
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


class FakeSession:
    """Отвечает реальными по формату тикерами Bybit/OKX (значения — из ответов 27.11.2026)."""

    def get(self, url, timeout):
        if "bybit" in url:
            return FakeResp({"result": {"list": [
                {"symbol": "GRAMUSDT", "lastPrice": "0.988", "bid1Price": "0.987", "ask1Price": "0.988"},
                {"symbol": "GRAMEUR", "lastPrice": "0.902", "bid1Price": "0.901", "ask1Price": "0.903"},
                {"symbol": "TONUSDT", "lastPrice": "9.99", "bid1Price": "9.98", "ask1Price": "9.99"},
                {"symbol": "NOTUSDT", "lastPrice": "0.000296", "bid1Price": "0.0002958", "ask1Price": "0.000296"},
            ]}})
        return FakeResp({"data": [
            {"instId": "GRAM-USDT", "last": "0.9873", "bidPx": "0.9868", "askPx": "0.9873"},
            {"instId": "GRAM-USDC", "last": "0.9841", "bidPx": "0.9845", "askPx": "0.9878"},
        ]})


def test_ton_quoted_from_gram_tickers():
    prices = asyncio.run(P.fetch_cex_prices(FakeSession()))
    assert prices["bybit"]["TON"] == {"last": 0.988, "bid": 0.987, "ask": 0.988}
    assert prices["okx"]["TON"] == {"last": 0.9873, "bid": 0.9868, "ask": 0.9873}
    # старый тикер TONUSDT (если вдруг появится — например, другой токен) не используется
    assert "TONUSDT" not in P._TARGET_SYMBOLS
    assert P._TARGET_SYMBOLS["GRAMUSDT"] == "TON"


def test_gas_price_from_cex_gram_first():
    dedust = {"TON": [{"address": "x", "assets": ("TON", "USDT"), "reserves": (100.0, 150.0), "fee": 0.001}]}
    prices = asyncio.run(P.fetch_cex_prices(FakeSession()))
    assert P.pick_ton_price(prices, dedust) == 0.988
    assert P.pick_ton_price({"bybit": {}, "okx": {}}, dedust) == 1.5  # DeDust — запасной вариант


def test_ton_label():
    assert P.coin_label("TON") == "GRAM (ex-TON)"
    assert P.coin_label("NOT") == "NOT"


# ---------- X Empire: только DEX↔DEX ----------

def test_x_not_requested_on_cex():
    assert not P.is_cex_listed("X")
    assert "X" not in P._TARGET_SYMBOLS.values()
    assert "X" not in P.ALERT_COINS


def test_x_row_has_only_dex_route(monkeypatch):
    async def ston(session, offer, ask, amount):
        return (amount * 0.01 if ask == "USDT" else amount / 0.01), "v1"

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    routes = {"X": [{"address": "x", "assets": ("X", "USDT"), "reserves": (1e8, 1e6), "fee": 0.0025}]}
    r = asyncio.run(P._dex_coin_result(None, "X", None, None, routes, 1000.0, 1.0))
    assert r["route1_label"] is None and r["route2_label"] is None and r["cex_name"] is None
    assert r["route3_label"].startswith("DEX") and r["route3_pct"] is not None


def test_listed_coin_without_quote_keeps_cex_rows(monkeypatch):
    """Временное отсутствие котировки ≠ отсутствие листинга: строки остаются, «нет данных»."""
    async def ston(session, offer, ask, amount):
        return 1.0, "v1"

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    r = asyncio.run(P._dex_coin_result(None, "NOT", None, None, {}, 1000.0, 1.0))
    assert r["route1_label"] == "CEX → STON.fi" and r["route1_pct"] is None
