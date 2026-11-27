import base64

import pytest

from app.services.prices import (
    TON_JETTONS,
    amm_out,
    build_dedust_routes,
    dedust_route_for,
    dedust_swap,
    normalize_address,
)

FEE = 0.0025


# ---------- x*y=k ----------

def test_amm_out_matches_constant_product_formula():
    # 100 в пул 1000/1000 без комиссии: 1000*100/(1000+100)
    assert amm_out(100, 1000, 1000, 0) == pytest.approx(90.909090909)


def test_amm_out_keeps_k_with_fee_on_input():
    ra, rb, amount = 5_000.0, 20_000.0, 300.0
    out = amm_out(amount, ra, rb, FEE)
    # инвариант на часть входа после комиссии
    assert (ra + amount * (1 - FEE)) * (rb - out) == pytest.approx(ra * rb)


def test_fee_reduces_output():
    assert amm_out(100, 1000, 1000, FEE) < amm_out(100, 1000, 1000, 0)


def test_price_impact_grows_with_volume():
    ra, rb = 1_000_000.0, 10_000.0  # спот 0.01
    small = amm_out(1_000, ra, rb, 0) / 1_000
    large = amm_out(500_000, ra, rb, 0) / 500_000
    assert small == pytest.approx(0.01, rel=1e-3)
    assert large < small * 0.7


def test_output_never_exceeds_reserve():
    out = amm_out(1_000_000, 10, 50, FEE)
    assert 49.9 < out < 50


@pytest.mark.parametrize("args", [(0, 10, 10), (-1, 10, 10), (5, 0, 10), (5, 10, 0)])
def test_amm_out_degenerate_inputs(args):
    assert amm_out(*args, FEE) == 0.0


# ---------- маршруты DeDust ----------

POOL_NOT_TON = {"assets": ("TON", "NOT"), "reserves": (10_000.0, 40_000_000.0), "fee": FEE}
POOL_TON_USDT = {"assets": ("TON", "USDT"), "reserves": (200_000.0, 300_000.0), "fee": 0.001}


def test_dedust_swap_two_hops_equals_manual_chain():
    route = [POOL_NOT_TON, POOL_TON_USDT]
    ton = amm_out(1_000_000, 40_000_000.0, 10_000.0, FEE)
    usdt = amm_out(ton, 200_000.0, 300_000.0, 0.001)
    assert dedust_swap(route, "NOT", 1_000_000) == pytest.approx(usdt)


def test_dedust_buy_route_is_reversed_sell_route():
    routes = {"NOT": [POOL_NOT_TON, POOL_TON_USDT]}
    assert dedust_route_for(routes, "NOT", "buy") == [POOL_TON_USDT, POOL_NOT_TON]
    coins = dedust_swap(dedust_route_for(routes, "NOT", "buy"), "USDT", 100)
    assert coins == pytest.approx(amm_out(amm_out(100, 300_000, 200_000, 0.001), 10_000, 40_000_000, FEE))


def test_dedust_swap_wrong_asset_returns_zero():
    assert dedust_swap([POOL_TON_USDT], "NOT", 100) == 0.0


# ---------- адреса ----------

def _crc16_xmodem(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def friendly(raw: str, bounceable: bool = True, urlsafe: bool = True) -> str:
    wc, h = raw.split(":")
    body = bytes([0x11 if bounceable else 0x51, int(wc) & 0xFF]) + bytes.fromhex(h)
    full = body + _crc16_xmodem(body).to_bytes(2, "big")
    enc = base64.urlsafe_b64encode if urlsafe else base64.b64encode
    return enc(full).decode()


USDT_RAW = "0:b113a994b5024a16719f69139328eb759596c38a25f59028b146fecdc3621dfe"


def test_normalize_address_formats_agree():
    assert normalize_address(TON_JETTONS["USDT"]) == USDT_RAW
    assert normalize_address(USDT_RAW.upper()) == USDT_RAW
    assert normalize_address(friendly(USDT_RAW, bounceable=False)) == USDT_RAW
    assert normalize_address(friendly(USDT_RAW, urlsafe=False)) == USDT_RAW


@pytest.mark.parametrize("bad", ["", "garbage", "0:zz", "EQshort"])
def test_normalize_address_rejects_garbage(bad):
    assert normalize_address(bad) is None


# ---------- разбор ответа /v2/pools ----------

def native():
    return {"type": "native", "metadata": {"symbol": "TON", "decimals": 9}}


def jetton(address: str):
    return {"type": "jetton", "address": address, "metadata": None}


def pool(a, b, ra, rb, fee="0.25", type_="volatile"):
    return {"type": type_, "tradeFee": fee, "assets": [a, b], "reserves": [str(ra), str(rb)]}


TON_USDT = pool(native(), jetton(TON_JETTONS["USDT"]), 200_000 * 10**9, 300_000 * 10**6, fee="0.1")


def test_native_ton_without_address_is_matched():
    routes = build_dedust_routes([TON_USDT])
    assert routes["TON"][0]["assets"] == ("TON", "USDT")
    assert routes["TON"][0]["reserves"] == (200_000.0, 300_000.0)
    assert routes["TON"][0]["fee"] == pytest.approx(0.001)


def test_raw_jetton_address_is_matched():
    not_raw = normalize_address(TON_JETTONS["NOT"])
    p = pool(jetton(not_raw), jetton(USDT_RAW), 10**9 * 10**9, 5_000 * 10**6)
    routes = build_dedust_routes([TON_USDT, p])
    assert routes["NOT"][0]["assets"] == ("NOT", "USDT")


def test_most_liquid_pool_wins_and_ton_pair_routes_via_ton_usdt():
    small_usdt = pool(jetton(TON_JETTONS["DOGS"]), jetton(TON_JETTONS["USDT"]), 10**6 * 10**9, 150 * 10**6)
    big_ton = pool(native(), jetton(TON_JETTONS["DOGS"]), 9_000 * 10**9, 400_000_000 * 10**9)
    routes = build_dedust_routes([small_usdt, TON_USDT, big_ton])
    assert [p["assets"] for p in routes["DOGS"]] == [("TON", "DOGS"), ("TON", "USDT")]


def test_most_liquid_of_several_usdt_pools():
    shallow = pool(jetton(TON_JETTONS["NOT"]), jetton(TON_JETTONS["USDT"]), 10**6 * 10**9, 100 * 10**6)
    deep = pool(jetton(TON_JETTONS["USDT"]), jetton(TON_JETTONS["NOT"]), 50_000 * 10**6, 10**8 * 10**9)
    routes = build_dedust_routes([shallow, TON_USDT, deep])
    chosen = routes["NOT"][0]
    reserves = dict(zip(chosen["assets"], chosen["reserves"]))
    assert reserves == {"USDT": 50_000.0, "NOT": 10**8}


def test_stable_and_empty_pools_skipped():
    stable = pool(jetton(TON_JETTONS["NOT"]), jetton(TON_JETTONS["USDT"]), 10**9, 10**9, type_="stable")
    empty = pool(jetton(TON_JETTONS["HMSTR"]), jetton(TON_JETTONS["USDT"]), 0, 10**6)
    routes = build_dedust_routes([TON_USDT, stable, empty])
    assert "NOT" not in routes and "HMSTR" not in routes


def test_no_ton_usdt_pool_means_no_routes():
    p = pool(jetton(TON_JETTONS["NOT"]), jetton(TON_JETTONS["USDT"]), 10**9, 10**9)
    assert build_dedust_routes([p]) == {}
