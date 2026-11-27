"""build_dedust_routes на урезанном реальном ответе api.dedust.io/v2/pools.

tests/fixtures/dedust_pools_sample.json — 15 пулов из настоящего ответа (без изменений):
пулы наших монет к USDT/TON плюс пограничные случаи — native TON с неизвестным
жетоном, пара неизвестных жетонов, пул с нулевыми резервами и stable-пул.
"""
import json
from pathlib import Path

import pytest

from app.services.prices import (
    DEX_SUPPORTED_COINS,
    apply_reserves,
    build_dedust_routes,
    dedust_route_for,
    dedust_swap,
    parse_dedust_pools,
)

FIXTURE = Path(__file__).parent / "fixtures" / "dedust_pools_sample.json"
TON_USDT = "EQA-X_yo3fzzbDbJ_0bzFWKqtRuZFIRa1sJsveZJ1YpViO3r"


@pytest.fixture(scope="module")
def raw_pools() -> list:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def routes(raw_pools) -> dict:
    return build_dedust_routes(raw_pools)


def test_fixture_is_real_format(raw_pools):
    assert 10 <= len(raw_pools) <= 20
    natives = [a for p in raw_pools for a in p["assets"] if a["type"] == "native"]
    assert natives and all("address" not in a for a in natives)  # у TON нет address


def test_all_supported_coins_found(routes):
    assert set(routes) == set(DEX_SUPPORTED_COINS)


def test_ton_uses_ton_usdt_pool_with_its_fee(routes):
    (pool,) = routes["TON"]
    assert pool["address"] == TON_USDT
    assert pool["assets"] == ("TON", "USDT")
    assert pool["fee"] == pytest.approx(0.001)  # tradeFee "0.1" — в процентах
    assert pool["reserves"] == pytest.approx((224131.114239675, 328325.558036))


@pytest.mark.parametrize("coin, pool_address", [
    # у этих монет пул к TON ликвиднее пула к USDT → маршрут через TON/USDT
    ("DOGS", "EQBjB_2TLdpOhhj25F_gYmM6fMb8hbI3rx-EA4g_ALr9O0RJ"),
    ("NOT", "EQCUhnOllvxtLDEj3_9k0yMeTQ4Wv6rFBtXr2wnzKzucZeER"),
    ("HMSTR", "EQDf4-vsa5g-o2r6hExk2c6SdkAcW0NJMCv_1Pp68iwfaTce"),
    # CATI: 92.76 TON (~136 USDT) против 130.7 USDT — TON-пул чуть ликвиднее
    ("CATI", "EQD3RMZD1i2EO1UFYJPwBuxqnesVejvn5SvZ5QIDfW76DJpy"),
])
def test_ton_paired_coins_route_via_ton_usdt(routes, coin, pool_address):
    assert [p["address"] for p in routes[coin]] == [pool_address, TON_USDT]
    assert routes[coin][0]["assets"] == ("TON", coin)


def test_x_uses_usdt_pool_when_more_liquid(routes):
    # X/USDT: 0.000603 USDT; X/TON: 0.00013 TON (~0.0002 USDT)
    assert [p["address"] for p in routes["X"]] == ["EQDrKpd4ahreskvD1loPFg9Cr7nBPz4CLF9h88R3FvkdJzxz"]


def test_edge_case_pools_not_used(routes, raw_pools):
    used = {p["address"] for route in routes.values() for p in route}
    stable = [p["address"] for p in raw_pools if p["type"] == "stable"]
    zero = [p["address"] for p in raw_pools if "0" in p["reserves"]]
    assert stable and zero
    assert not used & set(stable + zero)


def test_spot_price_sane(routes):
    # 1 USDT → NOT по маршруту USDT→TON→NOT: цена NOT порядка 1e-4 USDT
    not_per_usdt = dedust_swap(dedust_route_for(routes, "NOT", "buy"), "USDT", 1.0)
    assert 1e-5 < 1 / not_per_usdt < 1e-2


def test_parse_from_bytes_matches(raw_pools, routes):
    assert parse_dedust_pools(FIXTURE.read_bytes()) == routes


def test_apply_reserves_updates_shared_pool_everywhere(routes):
    fresh = {TON_USDT: (227_077_735_491_198, 224_673_340_228)}  # сырые единицы
    updated = apply_reserves(routes, fresh)
    for coin in ("TON", "NOT", "DOGS"):
        ton_usdt = [p for p in updated[coin] if p["address"] == TON_USDT][0]
        assert ton_usdt["reserves"] == pytest.approx((227077.735491198, 224673.340228))
    # остальные пулы и исходные маршруты не меняются
    assert updated["NOT"][0] is routes["NOT"][0]
    assert routes["TON"][0]["reserves"] == pytest.approx((224131.114239675, 328325.558036))


# ---------- возраст резервов ----------

from app.services.prices import route_reserves_at


def test_list_reserves_have_unknown_age(routes):
    assert all(p["reserves_at"] is None for route in routes.values() for p in route)
    assert route_reserves_at(routes["NOT"]) is None


def test_refreshed_reserves_carry_per_pool_time(routes):
    not_ton = routes["NOT"][0]["address"]
    raw = {TON_USDT: (227_077_735_491_198, 224_673_340_228), not_ton: (8_663_939_264_775, 29_088_479_728_710_122)}
    updated = apply_reserves(routes, raw, {TON_USDT: 1000.0, not_ton: 1003.0})
    assert [p["reserves_at"] for p in updated["NOT"]] == [1003.0, 1000.0]
    assert route_reserves_at(updated["NOT"]) == 1000.0  # возраст маршрута — по самому старому пулу
    # DOGS: свой пул не обновлялся → свежесть маршрута неизвестна
    assert route_reserves_at(updated["DOGS"]) is None
