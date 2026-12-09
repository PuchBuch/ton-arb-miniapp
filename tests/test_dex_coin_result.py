"""_dex_coin_result с замоканными simulate_stonfi и котировками CEX."""
import asyncio

import pytest

import app.services.prices as P

VOLUME = 1000.0
NOT_PRICE = 0.0003  # курс STON.fi в заглушке, USDT за 1 NOT
QUOTE = {"last": 0.0003, "bid": 0.000299, "ask": 0.000301}
TON_PRICE = 2.0
GAS_STON = P.GAS_TON_SWAP * TON_PRICE          # один свап на STON.fi
GAS_DEDUST = P.GAS_TON_SWAP * TON_PRICE        # одношаговый маршрут DeDust
ROUTES = {"NOT": [{"address": "pool", "assets": ("NOT", "USDT"),
                   "reserves": (2_000_000_000.0, 600_000.0), "fee": 0.0025}]}


class FakeSton:
    """Свап по фиксированному курсу; fail={"sell"/"buy"} — эти направления возвращают 0."""

    def __init__(self, fail=(), router="v1"):
        self.fail = set(fail)
        self.router = router
        self.calls = []

    async def __call__(self, session, offer, ask, amount):
        self.calls.append((offer, ask, amount))
        if ask == "USDT":
            return (0.0, None) if "sell" in self.fail else (amount * NOT_PRICE, self.router)
        return (0.0, None) if "buy" in self.fail else (amount / NOT_PRICE, self.router)


def run(monkeypatch, ston, quote=QUOTE, routes=ROUTES, cex_name="Bybit", ton_price=TON_PRICE):
    monkeypatch.setattr(P, "simulate_stonfi", ston)
    return asyncio.run(P._dex_coin_result(None, "NOT", cex_name, quote, routes, VOLUME, ton_price))


def expected_pct(profit):
    return round(profit / VOLUME * 100, 2)


def test_cex_to_ston_buys_at_ask(monkeypatch):
    r = run(monkeypatch, FakeSton())
    coins = (VOLUME * (1 - P.CEX_FEE) - P.WITHDRAW_FEE) / QUOTE["ask"]
    profit = coins * NOT_PRICE - GAS_STON - VOLUME
    assert r["route1_label"] == "Bybit → STON.fi"
    assert r["route1_usdt"] == round(profit, 2)
    assert r["route1_pct"] == expected_pct(profit)


def test_ston_to_cex_sells_at_bid(monkeypatch):
    r = run(monkeypatch, FakeSton())
    coins = (VOLUME - GAS_STON) / NOT_PRICE
    profit = coins * QUOTE["bid"] * (1 - P.CEX_FEE) - VOLUME
    assert r["route2_label"] == "STON.fi → Bybit"
    assert r["route2_usdt"] == round(profit, 2)
    assert r["ston_price"] == P._round_price((VOLUME - GAS_STON) / coins)


def test_dex_to_dex_picks_better_direction(monkeypatch):
    r = run(monkeypatch, FakeSton())
    route = ROUTES["NOT"]
    coins_ston = (VOLUME - GAS_STON) / NOT_PRICE
    p1 = P.dedust_swap(route, "NOT", coins_ston) - GAS_DEDUST - VOLUME
    coins_dedust = P.dedust_swap(list(reversed(route)), "USDT", VOLUME - GAS_DEDUST)
    p2 = coins_dedust * NOT_PRICE - GAS_STON - VOLUME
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


# ---------- газ ----------

def test_gas_scales_with_ton_price(monkeypatch):
    cheap = run(monkeypatch, FakeSton(), ton_price=1.0)
    pricey = run(monkeypatch, FakeSton(), ton_price=10.0)
    # route1: газ одного свапа STON.fi, разница = GAS_TON_SWAP × Δцены
    diff = cheap["route1_usdt"] - pricey["route1_usdt"]
    assert diff == pytest.approx(P.GAS_TON_SWAP * 9, abs=0.02)


def test_two_hop_dedust_route_uses_multihop_gas(monkeypatch):
    ton_usdt = {"address": "ton-usdt", "assets": ("TON", "USDT"), "reserves": (1e9, 2e9), "fee": 0.0}
    not_ton = {"address": "not-ton", "assets": ("TON", "NOT"), "reserves": (1e9, 1e9 * 2 / NOT_PRICE), "fee": 0.0}
    two_hop = {"NOT": [not_ton, ton_usdt]}
    ston = FakeSton(fail={"buy"})  # остаётся только DeDust → STON.fi
    r = run(monkeypatch, ston, routes=two_hop, ton_price=2.0)
    gas_dedust = P.GAS_TON_MULTIHOP * 2.0
    coins = P.dedust_swap(P.dedust_route_for(two_hop, "NOT", "buy"), "USDT", VOLUME - gas_dedust)
    expected = coins * NOT_PRICE - P.GAS_TON_SWAP * 2.0 - VOLUME
    assert r["route3_usdt"] == round(expected, 2)
    assert P.dedust_gas_ton(two_hop["NOT"]) == P.GAS_TON_MULTIHOP
    assert P.dedust_gas_ton(ROUTES["NOT"]) == P.GAS_TON_SWAP


def test_pick_ton_price_prefers_cex_then_dedust():
    dedust = {"TON": [{"address": "x", "assets": ("TON", "USDT"), "reserves": (100.0, 150.0), "fee": 0.001}]}
    assert P.pick_ton_price({"bybit": {"TON": {"last": 1.2, "bid": 1.19, "ask": 1.21}}}, dedust) == 1.2
    assert P.pick_ton_price({"okx": {"TON": {"last": 1.3, "bid": None, "ask": None}}}, dedust) == 1.3
    assert P.pick_ton_price({"bybit": {}, "okx": {}}, dedust) == pytest.approx(1.5)
    assert P.pick_ton_price({}, {}) is None


def test_best_cex_picked_per_direction(monkeypatch):
    """Покупка на CEX идёт с биржи с меньшим ask, продажа — с большим bid."""
    monkeypatch.setattr(P, "simulate_stonfi", FakeSton())
    quotes = {
        "Bybit": {"last": 0.00030, "bid": 0.000305, "ask": 0.000306},  # выгоднее продавать
        "OKX": {"last": 0.00029, "bid": 0.000291, "ask": 0.000292},    # выгоднее покупать
    }
    r = asyncio.run(P._dex_coin_result(
        None, "NOT", None, None, ROUTES, VOLUME, TON_PRICE, cex_quotes=quotes
    ))
    assert r["route1_label"] == "OKX → STON.fi"
    assert r["route2_label"] == "STON.fi → Bybit"


def test_cex_cex_route3_fields_are_none():
    r = P._cex_cex_result(
        "BTC",
        {"last": 60000.0, "bid": 59990.0, "ask": 60010.0},
        {"last": 60050.0, "bid": 60040.0, "ask": 60060.0},
        VOLUME,
    )
    assert r["route3_label"] is None
    assert r["route3_pct"] is None
    assert r["route3_usdt"] is None
