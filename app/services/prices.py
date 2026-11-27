import aiohttp

TON_JETTONS = {
    "TON": "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c",
    "USDT": "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs",
    "NOT": "EQAvlWFDxGF2lXm67y4yzC17wYKD9A0guwPkMs1gOsM__NOT",
    "DOGS": "EQCvxJy4eG8hyHBFsZ7eePxrRsUQSFE_jpptRAYBmcG_DOGS",
    "HMSTR": "EQAJ8uWd7EBqsmpSWaRdf_I-8R8-XHwh3gsNKhy-UrdrPcUo",
    "CATI": "EQD-cvR0Nz6XAyRBvbhz-abTrRC6sI5tvHvvpeQraV9UAAD7",
    "X": "EQB4zZusHsbU2vVTPqjhlokIOoiZhEdCMT703CWEzhTOo__X"
}

DECIMALS = {
    "TON": 9, "USDT": 6, "NOT": 9, "DOGS": 9,
    "HMSTR": 9, "CATI": 9, "X": 9
}

ALL_COINS = ["TON", "NOT", "DOGS", "HMSTR", "CATI", "X", "BTC", "ETH", "SOL"]
DEX_SUPPORTED_COINS = ["TON", "NOT", "DOGS", "HMSTR", "CATI", "X"]

async def fetch_cex_prices(session: aiohttp.ClientSession) -> dict:
    prices = {"bybit": {}, "okx": {}}
    target_symbols = {f"{c}USDT": c for c in ALL_COINS}

    try:
        async with session.get("https://api.bybit.com/v5/market/tickers?category=spot", timeout=5) as resp:
            data = await resp.json()
            for item in data.get("result", {}).get("list", []):
                sym = item["symbol"]
                if sym in target_symbols:
                    prices["bybit"][target_symbols[sym]] = float(item["lastPrice"])

        async with session.get("https://www.okx.com/api/v5/market/tickers?instType=SPOT", timeout=5) as resp:
            data = await resp.json()
            for item in data.get("data", []):
                inst_id = item["instId"].replace("-", "")
                if inst_id in target_symbols:
                    prices["okx"][target_symbols[inst_id]] = float(item["last"])
    except Exception as e:
        print(f"CEX fetch error: {e}")
    return prices

async def simulate_stonfi(session: aiohttp.ClientSession, offer_coin: str, ask_coin: str, amount: float) -> float:
    if amount <= 0 or offer_coin not in TON_JETTONS or ask_coin not in TON_JETTONS:
        return 0.0
    units = int(amount * (10 ** DECIMALS[offer_coin]))
    url = (
        f"https://api.ston.fi/v1/swap/simulate?"
        f"offer_address={TON_JETTONS[offer_coin]}&"
        f"ask_address={TON_JETTONS[ask_coin]}&"
        f"units={units}&slippage_tolerance=0.01"
    )
    try:
        async with session.post(url, timeout=5) as resp:
            if resp.status == 200:
                data = await resp.json()
                return int(data.get("ask_units", 0)) / (10 ** DECIMALS[ask_coin])
    except Exception:
        pass
    return 0.0

def amm_out(amount_in: float, reserve_in: float, reserve_out: float, fee: float) -> float:
    """Выход свапа в пуле x*y=k: комиссия удерживается со входа."""
    if amount_in <= 0 or reserve_in <= 0 or reserve_out <= 0:
        return 0.0
    amount_in_after_fee = amount_in * (1 - fee)
    return reserve_out * amount_in_after_fee / (reserve_in + amount_in_after_fee)

def dedust_swap(route: list, offer_coin: str, amount: float) -> float:
    """Прогоняет amount через цепочку пулов route, начиная с offer_coin.

    Каждый пул: {"assets": (coin_a, coin_b), "reserves": (ra, rb), "fee": float},
    резервы в человеческих единицах (с учётом decimals).
    """
    current = offer_coin
    for pool in route:
        a, b = pool["assets"]
        ra, rb = pool["reserves"]
        if current == a:
            amount, current = amm_out(amount, ra, rb, pool["fee"]), b
        elif current == b:
            amount, current = amm_out(amount, rb, ra, pool["fee"]), a
        else:
            return 0.0
    return amount

def dedust_route_for(routes: dict, coin: str, direction: str) -> list:
    """routes[coin] хранит путь coin → USDT; для USDT → coin берём его в обратном порядке."""
    route = routes.get(coin, [])
    return route if direction == "sell" else list(reversed(route))

async def fetch_dedust_rates(session: aiohttp.ClientSession) -> dict:
    """Возвращает {coin: [pool, ...]} — путь пулов DeDust от coin к USDT."""
    routes = {}
    try:
        async with session.get("https://api.dedust.io/v2/pools", timeout=6) as resp:
            if resp.status != 200:
                return routes
            pools = await resp.json()
            for pool in pools:
                assets = pool.get("assets", [])
                reserves = pool.get("reserves", [])
                if len(assets) != 2 or len(reserves) != 2:
                    continue
                addr0, addr1 = assets[0].get("address", ""), assets[1].get("address", "")
                res0, res1 = int(reserves[0]), int(reserves[1])
                if res0 == 0 or res1 == 0:
                    continue
                fee = float(pool.get("tradeFee", 0.25)) / 100

                for coin in DEX_SUPPORTED_COINS:
                    c_addr = TON_JETTONS[coin]
                    if addr0 == c_addr and addr1 == TON_JETTONS["USDT"]:
                        r_coin, r_usdt = res0, res1
                    elif addr1 == c_addr and addr0 == TON_JETTONS["USDT"]:
                        r_coin, r_usdt = res1, res0
                    else:
                        continue
                    routes[coin] = [{
                        "assets": (coin, "USDT"),
                        "reserves": (r_coin / 10 ** DECIMALS[coin], r_usdt / 10 ** DECIMALS["USDT"]),
                        "fee": fee,
                    }]
    except Exception as e:
        print(f"DeDust fetch error: {e}")
    return routes

async def calculate_full_arbitrage(session: aiohttp.ClientSession, volume_usdt: float = 1000.0) -> list:
    cex_prices = await fetch_cex_prices(session)
    dedust_routes = await fetch_dedust_rates(session)

    results = []
    gas_usdt = 0.35
    cex_fee = 0.001
    withdraw_fee = 0.25

    for coin in ALL_COINS:
        bybit_p = cex_prices.get("bybit", {}).get(coin)
        okx_p = cex_prices.get("okx", {}).get(coin)
        if not bybit_p and not okx_p:
            continue

        if coin in DEX_SUPPORTED_COINS:
            cex_p = bybit_p or okx_p
            cex_name = "Bybit" if bybit_p else "OKX"

            coins_from_cex = (volume_usdt * (1 - cex_fee) - withdraw_fee) / cex_p
            usdt_ston = await simulate_stonfi(session, coin, "USDT", coins_from_cex)
            profit_cex_ston = (usdt_ston - gas_usdt) - volume_usdt if usdt_ston else -volume_usdt

            coins_from_ston = await simulate_stonfi(session, "USDT", coin, volume_usdt - gas_usdt)
            usdt_cex = (coins_from_ston * cex_p) * (1 - cex_fee)
            profit_ston_cex = usdt_cex - volume_usdt if coins_from_ston else -volume_usdt

            profit_dex_to_dex = 0.0
            dex_route = "STON.fi ↔ DeDust"
            if dedust_routes.get(coin) and coins_from_ston > 0:
                # Продажа на DeDust по x*y=k с комиссией пула (учитывает price impact)
                usdt_dedust = dedust_swap(dedust_route_for(dedust_routes, coin, "sell"), coin, coins_from_ston)
                p1 = (usdt_dedust - gas_usdt) - volume_usdt
                coins_from_dedust = dedust_swap(dedust_route_for(dedust_routes, coin, "buy"), "USDT", volume_usdt - gas_usdt)
                usdt_back_ston = await simulate_stonfi(session, coin, "USDT", coins_from_dedust)
                p2 = (usdt_back_ston - gas_usdt) - volume_usdt if usdt_back_ston else -999
                if p1 >= p2:
                    profit_dex_to_dex, dex_route = p1, "STON.fi → DeDust"
                else:
                    profit_dex_to_dex, dex_route = p2, "DeDust → STON.fi"

            results.append({
                "type": "ton_dex",
                "coin": coin,
                "cex_name": cex_name,
                "cex_price": round(cex_p, 6),
                "ston_price": round(volume_usdt / coins_from_ston, 6) if coins_from_ston else 0,
                "route1_label": f"{cex_name} → STON.fi",
                "route1_pct": round((profit_cex_ston / volume_usdt) * 100, 2),
                "route1_usdt": round(profit_cex_ston, 2),
                "route2_label": f"STON.fi → {cex_name}",
                "route2_pct": round((profit_ston_cex / volume_usdt) * 100, 2),
                "route2_usdt": round(profit_ston_cex, 2),
                "route3_label": f"DEX ({dex_route})",
                "route3_pct": round((profit_dex_to_dex / volume_usdt) * 100, 2),
                "route3_usdt": round(profit_dex_to_dex, 2),
            })

        elif bybit_p and okx_p:
            coins_b = (volume_usdt * (1 - cex_fee) - 1.0) / bybit_p
            profit_b_to_o = (coins_b * okx_p * (1 - cex_fee)) - volume_usdt
            coins_o = (volume_usdt * (1 - cex_fee) - 1.0) / okx_p
            profit_o_to_b = (coins_o * bybit_p * (1 - cex_fee)) - volume_usdt

            results.append({
                "type": "cex_cex",
                "coin": coin,
                "cex_name": "Bybit / OKX",
                "cex_price": round(bybit_p, 2),
                "ston_price": round(okx_p, 2),
                "route1_label": "Bybit → OKX",
                "route1_pct": round((profit_b_to_o / volume_usdt) * 100, 2),
                "route1_usdt": round(profit_b_to_o, 2),
                "route2_label": "OKX → Bybit",
                "route2_pct": round((profit_o_to_b / volume_usdt) * 100, 2),
                "route2_usdt": round(profit_o_to_b, 2),
                "route3_label": None,
                "route3_pct": 0,
                "route3_usdt": 0,
            })

    return results
