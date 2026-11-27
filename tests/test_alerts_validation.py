import asyncio

import pytest
from pydantic import ValidationError

from app.database import MAX_ALERTS_PER_USER, add_alert, get_user_alerts, init_db
from app.main import CreateAlertBody
from app.services.prices import ALERT_COINS


def body(**overrides):
    data = {"coin": "TON", "pct": 2.5, "mins": 15}
    data.update(overrides)
    return CreateAlertBody(**data)


@pytest.mark.parametrize("pct", [0.1, 2.5, 50])
def test_pct_bounds_accepted(pct):
    assert body(pct=pct).pct == pct


@pytest.mark.parametrize("pct", [0.09, 0, -5, 50.01, float("nan"), float("inf")])
def test_pct_out_of_range_rejected(pct):
    with pytest.raises(ValidationError):
        body(pct=pct)


@pytest.mark.parametrize("mins", [1, 180])
def test_mins_bounds_accepted(mins):
    assert body(mins=mins).mins == mins


@pytest.mark.parametrize("mins", [0, -1, 181, 1.5])
def test_mins_out_of_range_rejected(mins):
    with pytest.raises(ValidationError):
        body(mins=mins)


@pytest.mark.parametrize("coin", ALERT_COINS)
def test_all_supported_coins_accepted(coin):
    assert body(coin=coin).coin == coin


def test_coin_normalized():
    assert body(coin="  not ").coin == "NOT"


@pytest.mark.parametrize("coin", ["DOGE", "", "USDT", "X", "x", "TON; DROP TABLE alerts"])
def test_unsupported_coin_rejected(coin):
    with pytest.raises(ValidationError):
        body(coin=coin)


def test_limit_per_user(db_path):
    async def scenario():
        await init_db()
        results = [await add_alert(1, "TON", 1, 5) for _ in range(MAX_ALERTS_PER_USER + 3)]
        other_user = await add_alert(2, "TON", 1, 5)
        return results, len(await get_user_alerts(1)), other_user

    results, stored, other_user = asyncio.run(scenario())
    assert results.count(True) == MAX_ALERTS_PER_USER
    assert results[MAX_ALERTS_PER_USER:] == [False] * 3
    assert stored == MAX_ALERTS_PER_USER
    assert other_user is True  # лимит у каждого пользователя свой


def test_limit_holds_under_concurrency(db_path):
    async def scenario():
        await init_db()
        results = await asyncio.gather(*[add_alert(7, "NOT", 1, 5) for _ in range(40)])
        return sum(results), len(await get_user_alerts(7))

    accepted, stored = asyncio.run(scenario())
    assert accepted == stored == MAX_ALERTS_PER_USER
