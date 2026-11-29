"""simulate_stonfi: запрос через роутеры v1 и v2, выбор лучшего результата."""
import asyncio
import json
import logging
from urllib.parse import parse_qs, urlparse

import pytest

import app.services.prices as P


class FakeResp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def text(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


class FakeSession:
    """Ответ /v1/swap/simulate по dex_version: число ask_units, "no_pool" или ("http", код, тело)."""

    def __init__(self, by_version):
        self.by_version = by_version
        self.requested = []

    def post(self, url, timeout):
        params = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        version = int(params["dex_version"])
        self.requested.append(version)
        answer = self.by_version[version]
        if answer == "no_pool":
            return FakeResp(400, '"1010: Could not find pool address for A / B and router R"')
        if isinstance(answer, tuple):
            return FakeResp(answer[1], answer[2])
        return FakeResp(200, json.dumps({
            "ask_units": str(answer),
            "router": {"address": "EQ...", "major_version": version, "minor_version": 0},
        }))


def simulate(session, offer="USDT", ask="TON", amount=100.0):
    return asyncio.run(P.simulate_stonfi(session, offer, ask, amount))


def test_dex_version_sent_as_number_for_both_routers():
    session = FakeSession({1: 101_523_167_796, 2: 101_869_998_129})
    simulate(session)
    assert sorted(session.requested) == [1, 2]  # "v2" API отклоняет — только число


def test_picks_v2_when_better():
    # реальные ask_units USDT→GRAM, 100 USDT (29.11.2026)
    amount, router = simulate(FakeSession({1: 101_523_167_796, 2: 101_869_998_129}))
    assert router == "v2"
    assert amount == pytest.approx(101.869998129)


def test_picks_v1_when_v2_pool_is_thin():
    # реальные ask_units USDT→NOT, 100 USDT: пул v2 почти пустой
    amount, router = simulate(FakeSession({1: 346_067_317_606_786, 2: 1_696_313_516_661}), ask="NOT")
    assert router == "v1"
    assert amount == pytest.approx(346067.317606786)


def test_missing_v2_pool_is_debug_not_warning(caplog):
    caplog.set_level(logging.DEBUG, logger="app.services.prices")
    amount, router = simulate(FakeSession({1: 3_943_368_710_102_334, 2: "no_pool"}), ask="DOGS")
    assert router == "v1" and amount > 0
    no_pool = [r for r in caplog.records if "1010" in r.getMessage()]
    assert no_pool and all(r.levelno == logging.DEBUG for r in no_pool)


def test_other_errors_logged_as_warning(caplog):
    caplog.set_level(logging.DEBUG, logger="app.services.prices")
    simulate(FakeSession({1: 5_000_000, 2: ("http", 500, "internal error")}), ask="NOT")
    assert any(r.levelno == logging.WARNING and "HTTP 500" in r.getMessage() for r in caplog.records)


def test_both_failed():
    assert simulate(FakeSession({1: "no_pool", 2: "no_pool"})) == (0.0, None)


def test_invalid_input_makes_no_requests():
    session = FakeSession({})
    assert simulate(session, amount=0) == (0.0, None)
    assert simulate(session, ask="DOGE") == (0.0, None)
    assert session.requested == []


# ---------- роутер в ответе API ----------

def test_routers_reported_per_route(monkeypatch):
    async def ston(session, offer, ask, amount):
        # покупка на STON.fi лучше через v2, продажа — через v1
        return (amount / 0.0003, "v2") if ask != "USDT" else (amount * 0.0003, "v1")

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    quote = {"last": 0.0003, "bid": 0.000299, "ask": 0.000301}
    routes = {"NOT": [{"address": "p", "assets": ("NOT", "USDT"), "reserves": (2e9, 6e5), "fee": 0.0025}]}
    r = asyncio.run(P._dex_coin_result(None, "NOT", "Bybit", quote, routes, 1000.0, 1.0))
    assert r["route1_ston_router"] == "v1"  # CEX → продажа на STON.fi
    assert r["route2_ston_router"] == "v2"  # покупка на STON.fi → CEX
    expected = "v2" if r["route3_label"] == "DEX (STON.fi → DeDust)" else "v1"
    assert r["route3_ston_router"] == expected


def test_router_null_when_route_has_no_data(monkeypatch):
    async def ston(session, offer, ask, amount):
        return 0.0, None

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    r = asyncio.run(P._dex_coin_result(None, "NOT", None, None, {}, 1000.0, 1.0))
    assert r["route1_ston_router"] is None
    assert r["route2_ston_router"] is None
    assert r["route3_ston_router"] is None
