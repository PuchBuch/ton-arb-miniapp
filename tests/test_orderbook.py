"""L2-стаканы (VWAP), статус ввода/вывода и реальные комиссии вывода."""
import asyncio

import pytest

import app.services.prices as P


def test_parse_book_levels_handles_bybit_and_okx_shapes():
    raw = [["1.5", "100", "0", "2"], ["0", "50"], ["bad", "10"], ["1.6", "25.5"]]
    assert P.parse_book_levels(raw) == [(1.5, 100.0), (1.6, 25.5)]


def test_fill_buy_orderbook_walks_multiple_levels():
    # 100 @ 1.0 (=100 USDT), 100 @ 1.1 (=110 USDT)
    asks = [(1.0, 100.0), (1.1, 100.0)]
    coins, avg = P.fill_buy_orderbook(asks, 155.0)
    assert coins == pytest.approx(150.0)
    assert avg == pytest.approx(155.0 / 150.0)


def test_fill_buy_orderbook_returns_none_when_too_shallow():
    asks = [(1.0, 50.0), (1.1, 20.0)]  # всего 72 USDT
    assert P.fill_buy_orderbook(asks, 100.0) is None


def test_fill_sell_orderbook_walks_multiple_levels():
    bids = [(2.0, 10.0), (1.8, 20.0)]
    usdt, avg = P.fill_sell_orderbook(bids, 15.0)
    expected_usdt = 10.0 * 2.0 + 5.0 * 1.8
    assert usdt == pytest.approx(expected_usdt)
    assert avg == pytest.approx(expected_usdt / 15.0)


def test_fill_sell_orderbook_returns_none_when_too_shallow():
    bids = [(2.0, 10.0)]
    assert P.fill_sell_orderbook(bids, 25.0) is None


def test_dex_coin_result_uses_l2_orderbook_and_marks_shallow(monkeypatch):
    async def ston(session, offer, ask, amount):
        return (amount * 1.0 if ask == "USDT" else amount / 1.0), "v1"

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    shallow_quote = {
        "last": 1.0,
        "bid": 0.99,
        "ask": 1.01,
        "asks": [(1.01, 50.0)],   # всего ~50.5 USDT, не хватит на 1000 USDT
        "bids": [(0.99, 5000.0)],
    }
    r = asyncio.run(P._dex_coin_result(
        None, "TON", "Bybit", shallow_quote, {}, 1000.0, 1.0
    ))
    assert r["route1_pct"] is None
    assert r["route1_depth_short"] is True
    assert r["route2_pct"] is not None
    assert r["route2_depth_short"] is False


def test_dex_coin_result_prefers_open_withdraw_exchange_and_uses_real_fee(monkeypatch):
    async def ston(session, offer, ask, amount):
        return (amount * 1.0 if ask == "USDT" else amount / 1.0), "v1"

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    quotes = {
        "Bybit": {"last": 1.0, "bid": 1.0, "ask": 0.95},  # дешевле, но вывод закрыт
        "OKX": {"last": 1.0, "bid": 1.0, "ask": 1.0},     # вывод открыт, комиссия 5 TON
    }
    statuses = {
        "Bybit": {"deposit_open": True, "withdraw_open": False, "withdraw_fee": 0.1},
        "OKX": {"deposit_open": True, "withdraw_open": True, "withdraw_fee": 5.0},
    }
    r = asyncio.run(P._dex_coin_result(
        None, "TON", None, None, {}, 1000.0, 1.0,
        cex_quotes=quotes, coin_statuses=statuses,
    ))
    assert r["route1_label"] == "OKX → STON.fi"
    assert r["route1_suspended"] is False
    # Проверяем, что вычлась реальная комиссия 5 TON + газ 0.05 TON + CEX_FEE 0.1%
    expected_coins = 1000.0 * (1 - P.CEX_FEE) / 1.0 - 5.0
    expected_profit = expected_coins - (P.GAS_TON_SWAP * 1.0) - 1000.0
    assert r["route1_usdt"] == round(expected_profit, 2)


def test_dex_coin_result_marks_suspended_when_no_open_exchange(monkeypatch):
    async def ston(session, offer, ask, amount):
        return (amount * 1.0 if ask == "USDT" else amount / 1.0), "v1"

    monkeypatch.setattr(P, "simulate_stonfi", ston)
    quotes = {"Bybit": {"last": 1.0, "bid": 1.0, "ask": 1.0}}
    statuses = {"Bybit": {"deposit_open": False, "withdraw_open": False, "withdraw_fee": 0.1}}
    r = asyncio.run(P._dex_coin_result(
        None, "TON", None, None, {}, 1000.0, 1.0,
        cex_quotes=quotes, coin_statuses=statuses,
    ))
    assert r["route1_suspended"] is True
    assert r["route2_suspended"] is True


def test_cex_cex_respects_orderbook_depth():
    bybit = {"last": 100.0, "bid": 99.0, "ask": 101.0, "asks": [(101.0, 2.0)], "bids": [(99.0, 50.0)]}
    okx = {"last": 100.0, "bid": 99.5, "ask": 100.5, "asks": [(100.5, 50.0)], "bids": [(99.5, 50.0)]}
    r = P._cex_cex_result("SOL", bybit, okx, 1000.0)
    # На Bybit только 2 SOL (~202 USDT), для покупки на 1000 USDT глубины не хватает
    assert r["route1_pct"] is None and r["route1_depth_short"] is True
    assert r["route2_pct"] is not None and r["route2_depth_short"] is False
