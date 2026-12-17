"""Swap.coffee DEX-агрегатор, сборка транзакций TonConnect и /api/swap/prepare."""
import asyncio

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import app.main as M
import app.services.prices as P
from conftest import default_fields, make_init_data


class FakeResp:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def json(self):
        return self._payload

    async def text(self):
        return str(self._payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


class FakeSwapCoffeeSession:
    def __init__(self, route_resp=None, tx_resp=None):
        self.route_resp = route_resp or FakeResp(200, {
            "output_amount": 1234.5,
            "recommended_gas": 0.06,
            "price_impact": 0.002,
            "paths": [{"step": 1}],
        })
        self.tx_resp = tx_resp or FakeResp(200, {
            "route_id": 99,
            "transactions": [
                {"address": "EQrouter", "value": "106000000", "cell": "te6ccg==", "stateInit": "te6state"},
            ],
        })
        self.calls = []

    def post(self, url, json, headers, timeout):
        self.calls.append((url, json, headers))
        if url.endswith("/v1/route"):
            return self.route_resp
        return self.tx_resp


def test_swap_coffee_token_mapping():
    assert P.swap_coffee_token("TON") == {"blockchain": "ton", "address": "native"}
    assert P.swap_coffee_token("NOT") == {"blockchain": "ton", "address": P.TON_JETTONS["NOT"]}


def test_simulate_swap_coffee_none_session_returns_none():
    assert asyncio.run(P.simulate_swap_coffee(None, "USDT", "TON", 100.0)) is None


def test_build_swap_coffee_transactions_formats_tonconnect_messages():
    session = FakeSwapCoffeeSession()
    res = asyncio.run(P.build_swap_coffee_transactions(
        session, "USDT", "TON", 100.0, "UQsender1234567890", slippage=0.01
    ))
    assert res["route_id"] == 99
    assert res["output_amount"] == 1234.5
    assert res["messages"] == [{
        "address": "EQrouter",
        "amount": "106000000",
        "payload": "te6ccg==",
        "stateInit": "te6state",
    }]
    route_url, route_body, _ = session.calls[0]
    assert route_url.endswith("/v1/route")
    assert route_body["input_amount"] == 100.0
    assert route_body["input_token"]["address"] == P.TON_JETTONS["USDT"]
    assert route_body["output_token"]["address"] == "native"


def test_aggregator_beats_stonfi_updates_route_label(monkeypatch):
    async def ston(session, offer, ask, amount):
        # STON.fi хуже агрегатора
        return (amount * 0.9 if ask == "USDT" else amount / 1.1), "v1"

    async def agg(session, offer, ask, amount):
        return {
            "output_amount": amount * 1.05 if ask == "USDT" else amount * 1.05,
            "recommended_gas": 0.05,
            "price_impact": 0.001,
            "paths": [{}],
        }

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    monkeypatch.setattr(P, "simulate_swap_coffee", agg)
    quote = {"last": 1.0, "bid": 1.0, "ask": 1.0}
    r = asyncio.run(P._dex_coin_result(
        None, "TON", "Bybit", quote, {}, 1000.0, 1.0, use_aggregator=True
    ))
    assert r["route1_label"] == "Bybit → Swap.coffee"
    assert r["route2_label"] == "Swap.coffee → Bybit"
    assert r["route1_ston_router"] is None
    assert r["route2_ston_router"] is None


@pytest.mark.parametrize("bad", [
    {"coin": "BTC"},
    {"amount": 0},
    {"amount": -10},
    {"sender_address": "short"},
    {"slippage": 0.9},
])
def test_prepare_swap_body_validation(bad):
    base = {"coin": "TON", "direction": "buy", "amount": 100, "sender_address": "UQsender1234567890"}
    base.update(bad)
    with pytest.raises(ValidationError):
        M.PrepareSwapBody(**base)


def test_api_prepare_swap_requires_auth_and_handles_502(monkeypatch):
    body = M.PrepareSwapBody(coin="TON", direction="buy", amount=100, sender_address="UQsender1234567890")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(M.api_prepare_swap(body, x_telegram_init_data=""))
    assert exc.value.status_code == 401

    async def fail_build(*args, **kwargs):
        return None

    monkeypatch.setattr(M, "build_swap_coffee_transactions", fail_build)
    init_data = make_init_data(default_fields())
    with pytest.raises(HTTPException) as exc502:
        asyncio.run(M.api_prepare_swap(body, x_telegram_init_data=init_data))
    assert exc502.value.status_code == 502
