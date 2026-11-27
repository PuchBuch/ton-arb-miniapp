"""/api/spreads: округление объёма для кэша. Эндпоинт вызывается напрямую (без HTTP-клиента)."""
import asyncio

import pytest
from fastapi import HTTPException

import app.main as M
from conftest import default_fields, make_init_data


@pytest.mark.parametrize("volume, expected", [
    (1, 50), (10, 50), (50, 50), (74.99, 50), (75, 100), (124, 100), (125, 150),
    (1000, 1000), (1024, 1000), (1025, 1050), (1_000_000, 1_000_000),
])
def test_cache_volume_rounds_to_50(volume, expected):
    assert M.cache_volume(volume) == expected


@pytest.fixture
def fake_calc(monkeypatch):
    calls = []

    async def calc(session, volume_usdt):
        calls.append(volume_usdt)
        return [{"coin": "NOT", "volume": volume_usdt}]

    monkeypatch.setattr(M, "calculate_full_arbitrage", calc)
    monkeypatch.setattr(M, "_spreads_cache", {})
    monkeypatch.setattr(M, "_spreads_locks", {})
    return calls


def call(volume, init_data=None):
    init_data = init_data if init_data is not None else make_init_data(default_fields())
    return asyncio.run(M.api_spreads(volume=volume, x_telegram_init_data=init_data))


def test_close_volumes_share_one_calculation(fake_calc):
    first = call(1010)
    second = call(1020)
    assert fake_calc == [1000.0]  # оба запроса попали в ключ 1000
    assert first["volume"] == second["volume"] == 1000
    assert second["spreads"] == first["spreads"]


def test_different_bucket_recalculates(fake_calc):
    call(1000)
    call(1100)
    assert fake_calc == [1000.0, 1100.0]


@pytest.mark.parametrize("volume", [0, -5, 1_000_001, float("nan")])
def test_invalid_volume(fake_calc, volume):
    with pytest.raises(HTTPException) as exc:
        call(volume)
    assert exc.value.status_code == 400
    assert fake_calc == []


def test_requires_init_data(fake_calc):
    with pytest.raises(HTTPException) as exc:
        call(1000, init_data="")
    assert exc.value.status_code == 401


def test_updated_at_returned_and_stable_from_cache(fake_calc):
    from datetime import datetime, timezone

    first = call(1000)
    ts = datetime.fromisoformat(first["updated_at"])
    assert ts.tzinfo is not None
    assert abs((datetime.now(timezone.utc) - ts).total_seconds()) < 5
    # из кэша — тот же момент расчёта, а не время запроса
    assert call(1000)["updated_at"] == first["updated_at"]
    assert fake_calc == [1000.0]


def test_reserves_age_computed_at_response_time():
    payload = {"spreads": [
        {"type": "ton_dex", "coin": "NOT", "dedust_reserves_at": 1000.0},
        {"type": "ton_dex", "coin": "X", "dedust_reserves_at": None},
        {"type": "cex_cex", "coin": "BTC"},
    ], "volume": 1000, "updated_at": "x"}
    out = M.with_reserves_age(payload, now=1075.4)
    not_row, x_row, btc_row = out["spreads"]
    assert not_row["dedust_reserves_age"] == 75 and "dedust_reserves_at" not in not_row
    assert x_row["dedust_reserves_age"] is None
    assert "dedust_reserves_age" not in btc_row
    # кэшированный payload не меняется
    assert payload["spreads"][0]["dedust_reserves_at"] == 1000.0


def test_cached_response_age_grows(fake_calc, monkeypatch):
    real_now = M.time.time  # исходная функция: M.time — это сам модуль time

    async def calc(session, volume_usdt):
        return [{"type": "ton_dex", "coin": "NOT", "dedust_reserves_at": real_now() - 10}]

    monkeypatch.setattr(M, "calculate_full_arbitrage", calc)
    first = call(1000)["spreads"][0]["dedust_reserves_age"]
    monkeypatch.setattr(M.time, "time", lambda: real_now() + 55)
    later = call(1000)["spreads"][0]["dedust_reserves_age"]  # из кэша
    assert first == 10 and later == 65
