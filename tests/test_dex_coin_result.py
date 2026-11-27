"""_dex_coin_result с замоканными simulate_stonfi и котировками CEX."""
import asyncio

import pytest

import app.services.prices as P

VOLUME = 1000.0
NOT_PRICE = 0.0003  # курс STON.fi в заглушке, USDT за 1 NOT
QUOTE = {"last": 0.0003, "bid": 0.000299, "ask": 0.000301}
ROUTES = {"NOT": [{"address": "pool", "assets": ("NOT", "USDT"),
                   "reserves": (2_000_000_000.0, 600_000.0), "fee": 0.0025}]}


class FakeSton:
    """Свап по фиксированному курсу; fail={"sell"/"buy"} — эти направления возвращают 0."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = []

    async def __call__(self, session, offer, ask, amount):
        self.calls.append((offer, ask, amount))
        if ask == "USDT":
            return 0.0 if "sell" in self.fail else amount * NOT_PRICE
        return 0.0 if "buy" in self.fail else amount / NOT_PRICE


def run(monkeypatch, ston, quote=QUOTE, routes=ROUTES, cex_name="Bybit"):
    monkeypatch.setattr(P, "simulate_stonfi", ston)
    return asyncio.run(P._dex_coin_result(None, "NOT", cex_name, quote, routes, VOLUME))


def expected_pct(profit):
    return round(profit / VOLUME * 100, 2)


def test_cex_to_ston_buys_at_ask(monkeypatch):
    r = run(monkeypatch, FakeSton())
    coins = (VOLUME * (1 - P.CEX_FEE) - P.WITHDRAW_FEE) / QUOTE["ask"]
    profit = coins * NOT_PRICE - P.GAS_USDT - VOLUME
    assert r["route1_label"] == "Bybit → STON.fi"
    assert r["route1_usdt"] == round(profit, 2)
    assert r["route1_pct"] == expected_pct(profit)


def test_ston_to_cex_sells_at_bid(monkeypatch):
    r = run(monkeypatch, FakeSton())
    coins = (VOLUME - P.GAS_USDT) / NOT_PRICE
    profit = coins * QUOTE["bid"] * (1 - P.CEX_FEE) - VOLUME
    assert r["route2_label"] == "STON.fi → Bybit"
    assert r["route2_usdt"] == round(profit, 2)
    assert r["ston_price"] == round(VOLUME / coins, 6)


def test_dex_to_dex_picks_better_direction(monkeypatch):
    r = run(monkeypatch, FakeSton())
    route = ROUTES["NOT"]
    coins_ston = (VOLUME - P.GAS_USDT) / NOT_PRICE
    p1 = P.dedust_swap(route, "NOT", coins_ston) - P.GAS_USDT - VOLUME
    coins_dedust = P.dedust_swap(list(reversed(route)), "USDT", VOLUME - P.GAS_USDT)
    p2 = coins_dedust * NOT_PRICE - P.GAS_USDT - VOLUME
    best, label = max((p1, "STON.fi → DeDust"), (p2, "DeDust → STON.fi"))
    assert r["route3_label"] == f"DEX ({label})"
    assert r["route3_usdt"] == round(best, 2)


def test_dedust_price_impact_counted(monkeypatch):
    """Мелкий пул: продажа на DeDust по x*y=k даёт гораздо меньше спот-цены."""
    thin = {"NOT": [{**ROUTES["NOT"][0], "reserves": (3_000_000.0, 900.0)}]}  # спот тоже 0.0003
    r = run(monkeypatch, FakeSton(), routes=thin)
    assert r["route3_pct"] < -40  # по споту было бы ≈ -0.3 %


def test_failed_ston_sell_gives_null_route1(monkeypatch):
    r = run(monkeypatch, FakeSton(fail={"sell"}))
    assert r["route1_pct"] is None and r["route1_usdt"] is None
    assert r["route2_pct"] is not None
    # DeDust→STON.fi требует продажи на STON.fi — остаётся только STON.fi→DeDust
    assert r["route3_label"] == "DEX (STON.fi → DeDust)"


def test_failed_ston_buy_gives_null_route2(monkeypatch):
    r = run(monkeypatch, FakeSton(fail={"buy"}))
    assert r["route2_pct"] is None and r["ston_price"] is None
    assert r["route1_pct"] is not None
    assert r["route3_label"] == "DEX (DeDust → STON.fi)"


def test_all_ston_failed(monkeypatch):
    r = run(monkeypatch, FakeSton(fail={"sell", "buy"}))
    for key in ("route1_pct", "route1_usdt", "route2_pct", "route2_usdt", "route3_pct", "route3_usdt"):
        assert r[key] is None


def test_no_cex_quote(monkeypatch):
    ston = FakeSton()
    r = run(monkeypatch, ston, quote=None, cex_name=None)
    assert r["cex_price"] is None and r["cex_name"] == "CEX"
    assert r["route1_pct"] is None and r["route2_pct"] is None
    assert r["route3_pct"] is not None
    # продавать монеты «с биржи» не пытались
    assert all(amount != pytest.approx((VOLUME * (1 - P.CEX_FEE) - P.WITHDRAW_FEE) / QUOTE["ask"])
               for _, _, amount in ston.calls)


def test_quote_without_ask_treated_as_missing(monkeypatch):
    r = run(monkeypatch, FakeSton(), quote={"last": 0.0003, "bid": 0.000299, "ask": None})
    assert r["route1_pct"] is None and r["route2_pct"] is None


def test_no_dedust_route(monkeypatch):
    r = run(monkeypatch, FakeSton(), routes={})
    assert r["route3_pct"] is None and r["route3_usdt"] is None
    assert r["route1_pct"] is not None and r["route2_pct"] is not None
