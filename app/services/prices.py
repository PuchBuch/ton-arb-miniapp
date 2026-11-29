import asyncio
import base64
import binascii
import json
import logging
import time
from urllib.parse import quote, urlencode

import aiohttp

logger = logging.getLogger(__name__)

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

# Тикер монеты на Bybit/OKX, если он отличается от внутреннего имени.
# TON переименован в GRAM: с 16–22.06.2026 пары TON сняты с Bybit/OKX, торгуются GRAMUSDT / GRAM-USDT.
# В блокчейне актив прежний — нативный (STON.fi: тот же адрес EQAAAA…M9c, DeDust: type=native).
# None — монета на Bybit/OKX не торгуется: X Empire там не найден (27.11.2026 нет ни X,
# ни XEMPIRE-подобных тикеров; X* на OKX — токенизированные акции), поэтому X только DEX↔DEX.
CEX_SYMBOLS = {"TON": "GRAM", "X": None}

def is_cex_listed(coin: str) -> bool:
    return CEX_SYMBOLS.get(coin, coin) is not None

# Алерты считаются по ценам CEX — монеты без листинга для них недоступны
ALERT_COINS = [c for c in ALL_COINS if is_cex_listed(c)]

# Имя для интерфейса и сообщений бота
COIN_LABELS = {"TON": "GRAM (ex-TON)"}

def coin_label(coin: str) -> str:
    return COIN_LABELS.get(coin, coin)

# ---------- ссылки на DEX ----------
# Жетоны — только по адресу контракта из TON_JETTONS: тикер может принадлежать поддельному жетону.
# Форматы проверены вручную 28.11.2026:
#   жетон, STON.fi:  https://app.ston.fi/swap?chartVisible=false&ft=<адрес USDT>&tt=<адрес жетона>
#   жетон, DeDust:   https://dedust.io/swap/<адрес USDT>/<адрес жетона>
#   нативный GRAM (ex-TON), STON.fi: ...&ft=<адрес USDT>&tt=GRAM
#       (с ft=USDT по тикеру STON.fi при редиректе теряет ft — поэтому USDT адресом)
#   нативный GRAM (ex-TON), DeDust:  https://dedust.io/swap/USDT/GRAM
NATIVE_LINK_ID = "GRAM"

def _path_segment(value: str) -> str:
    """Аналог encodeURIComponent для сегмента пути."""
    return quote(value, safe="")

def dex_links(coin: str) -> dict:
    """Ссылки на свап USDT → coin на STON.fi и DeDust."""
    usdt = TON_JETTONS["USDT"]
    native = coin == "TON"
    ask = NATIVE_LINK_ID if native else TON_JETTONS[coin]

    # urlencode — аналог URLSearchParams: значения экранируются
    ston_query = urlencode({"chartVisible": "false", "ft": usdt, "tt": ask})
    dedust_from = "USDT" if native else usdt
    return {
        "stonfi": f"https://app.ston.fi/swap?{ston_query}",
        "dedust": f"https://dedust.io/swap/{_path_segment(dedust_from)}/{_path_segment(ask)}",
    }

_TARGET_SYMBOLS = {f"{CEX_SYMBOLS.get(c, c)}USDT": c for c in ALL_COINS if is_cex_listed(c)}

def _to_price(value) -> float | None:
    """Цена из тикера: пустая строка/0/мусор → None."""
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None

def make_quote(last, bid, ask) -> dict | None:
    """Котировка {"last", "bid", "ask"}; None, если нет last."""
    last = _to_price(last)
    if last is None:
        return None
    return {"last": last, "bid": _to_price(bid), "ask": _to_price(ask)}

def has_book(quote: dict | None) -> bool:
    """Есть ли и bid, и ask — без них по стакану не посчитать."""
    return bool(quote and quote.get("bid") and quote.get("ask"))

async def _fetch_bybit(session: aiohttp.ClientSession) -> dict:
    quotes = {}
    try:
        async with session.get("https://api.bybit.com/v5/market/tickers?category=spot", timeout=5) as resp:
            data = await resp.json()
            for item in data.get("result", {}).get("list", []):
                coin = _TARGET_SYMBOLS.get(item.get("symbol"))
                if coin:
                    quote = make_quote(item.get("lastPrice"), item.get("bid1Price"), item.get("ask1Price"))
                    if quote:
                        quotes[coin] = quote
    except Exception as e:
        logger.warning("Bybit fetch error: %s", e)
    return quotes

async def _fetch_okx(session: aiohttp.ClientSession) -> dict:
    quotes = {}
    try:
        async with session.get("https://www.okx.com/api/v5/market/tickers?instType=SPOT", timeout=5) as resp:
            data = await resp.json()
            for item in data.get("data", []):
                coin = _TARGET_SYMBOLS.get(item.get("instId", "").replace("-", ""))
                if coin:
                    quote = make_quote(item.get("last"), item.get("bidPx"), item.get("askPx"))
                    if quote:
                        quotes[coin] = quote
    except Exception as e:
        logger.warning("OKX fetch error: %s", e)
    return quotes

async def fetch_cex_prices(session: aiohttp.ClientSession) -> dict:
    """{"bybit": {coin: quote}, "okx": {coin: quote}}, quote = {"last", "bid", "ask"}."""
    bybit, okx = await asyncio.gather(_fetch_bybit(session), _fetch_okx(session))
    return {"bybit": bybit, "okx": okx}

# Роутеры STON.fi v1 и v2. Параметр dex_version у /v1/swap/simulate — номер версии
# (DexMajorVersion в api.ston.fi/api-doc/openapi.json; "v2" сервер отклоняет с 400).
#
# Сравнение 29.11.2026 (ask_units, 100 и 1000 USDT в обе стороны):
#   GRAM: v2 лучше v1 — покупка +0.34 %, продажа +0.06 %; без dex_version API
#         выбирает v2 для покупки, но v1 для продажи (т.е. не всегда лучший)
#   NOT:  пул v2 почти пустой — хуже v1 на ~99.5 %
#   DOGS: пула v2 нет (HTTP 400, "1010: Could not find pool address")
# Поэтому запрашиваем обе версии и берём лучший выход.
STON_DEX_VERSIONS = (1, 2)
STON_NO_POOL_ERROR = "1010:"  # пула для этой версии нет — штатная ситуация

async def _simulate_stonfi_version(session: aiohttp.ClientSession, offer_coin: str, ask_coin: str,
                                   amount: float, dex_version: int) -> tuple[float, str | None]:
    """Симуляция через роутер конкретной версии: (выход, "v1"/"v2") или (0.0, None)."""
    query = urlencode({
        "offer_address": TON_JETTONS[offer_coin],
        "ask_address": TON_JETTONS[ask_coin],
        "units": int(amount * (10 ** DECIMALS[offer_coin])),
        "slippage_tolerance": "0.01",
        "dex_version": dex_version,
    })
    try:
        async with session.post(f"https://api.ston.fi/v1/swap/simulate?{query}", timeout=5) as resp:
            body = await resp.text()
            if resp.status != 200:
                level = logging.DEBUG if STON_NO_POOL_ERROR in body else logging.WARNING
                logger.log(
                    level, "STON.fi simulate v%s %s→%s failed: HTTP %s, body: %s",
                    dex_version, offer_coin, ask_coin, resp.status, body[:500],
                )
                return 0.0, None
            try:
                data = json.loads(body)
                ask_amount = int(data["ask_units"]) / (10 ** DECIMALS[ask_coin])
                major = (data.get("router") or {}).get("major_version", dex_version)
                return ask_amount, f"v{major}"
            except (ValueError, KeyError, TypeError):
                logger.warning(
                    "STON.fi simulate v%s %s→%s: unexpected response, body: %s",
                    dex_version, offer_coin, ask_coin, body[:500],
                )
    except Exception:
        logger.exception("STON.fi simulate v%s %s→%s request error", dex_version, offer_coin, ask_coin)
    return 0.0, None

async def simulate_stonfi(session: aiohttp.ClientSession, offer_coin: str, ask_coin: str,
                          amount: float) -> tuple[float, str | None]:
    """Лучший выход STON.fi среди роутеров v1/v2: (выход, использованный роутер) или (0.0, None)."""
    if amount <= 0 or offer_coin not in TON_JETTONS or ask_coin not in TON_JETTONS:
        return 0.0, None
    results = await asyncio.gather(*(
        _simulate_stonfi_version(session, offer_coin, ask_coin, amount, v) for v in STON_DEX_VERSIONS
    ))
    best = max(results, key=lambda r: r[0])
    return best if best[0] > 0 else (0.0, None)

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

def normalize_address(addr: str) -> str | None:
    """Приводит адрес TON к raw-виду 'wc:hex'.

    Принимает raw ('0:abcd…') и user-friendly (EQ…/UQ…, base64 и base64url).
    """
    if not addr:
        return None
    addr = addr.strip()
    try:
        if ":" in addr:
            wc, h = addr.split(":", 1)
            return f"{int(wc)}:{bytes.fromhex(h).hex()}"
        data = base64.urlsafe_b64decode(addr.replace("+", "-").replace("/", "_") + "==")
        if len(data) != 36:
            return None
        wc = int.from_bytes(data[1:2], "big", signed=True)
        return f"{wc}:{data[2:34].hex()}"
    except (ValueError, binascii.Error):
        return None

# raw-адрес жетона → тикер (нативный TON адреса в DeDust не имеет, он определяется по type)
_JETTON_BY_RAW = {
    normalize_address(addr): coin for coin, addr in TON_JETTONS.items() if coin != "TON"
}

def _dedust_asset_coin(asset: dict) -> str | None:
    if asset.get("type") == "native":
        return "TON"
    if asset.get("type") == "jetton":
        return _JETTON_BY_RAW.get(normalize_address(asset.get("address", "")))
    return None

def build_dedust_routes(pools: list) -> dict:
    """Из ответа api.dedust.io/v2/pools строит {coin: [pool, ...]} — путь от coin к USDT.

    Для каждой монеты берётся пул с максимальной ликвидностью среди пар к USDT и к TON
    (ликвидность в USDT = 2 × стоимость котируемой стороны). Если лучший пул — к TON,
    маршрут продолжается через самый ликвидный пул TON/USDT.
    """
    candidates = []  # (coin, quote, pool)
    for pool in pools:
        # stable-пулы используют другую кривую, x*y=k к ним неприменима
        if pool.get("type") != "volatile":
            continue
        assets = pool.get("assets") or []
        reserves = pool.get("reserves") or []
        if len(assets) != 2 or len(reserves) != 2:
            continue
        c0, c1 = _dedust_asset_coin(assets[0]), _dedust_asset_coin(assets[1])
        if not c0 or not c1 or c0 == c1:
            continue
        try:
            r0 = int(reserves[0]) / 10 ** DECIMALS[c0]
            r1 = int(reserves[1]) / 10 ** DECIMALS[c1]
            fee = float(pool.get("tradeFee", 0.25)) / 100
        except (TypeError, ValueError):
            continue
        if r0 <= 0 or r1 <= 0:
            continue
        # reserves_at = None: резервы из /v2/pools неизвестной свежести (бывают сильно устаревшими)
        p = {"address": pool.get("address"), "assets": (c0, c1), "reserves": (r0, r1), "fee": fee,
             "reserves_at": None}
        for coin, quote in ((c0, c1), (c1, c0)):
            if quote in ("USDT", "TON") and coin != "USDT":
                candidates.append((coin, quote, p))

    def reserve_of(p: dict, coin: str) -> float:
        return p["reserves"][p["assets"].index(coin)]

    ton_usdt_pools = [p for coin, quote, p in candidates if coin == "TON" and quote == "USDT"]
    if not ton_usdt_pools:
        return {}
    ton_usdt = max(ton_usdt_pools, key=lambda p: reserve_of(p, "USDT"))
    ton_price = reserve_of(ton_usdt, "USDT") / reserve_of(ton_usdt, "TON")

    best = {}  # coin -> (liquidity_usdt, quote, pool)
    for coin, quote, p in candidates:
        if coin not in DEX_SUPPORTED_COINS:
            continue
        quote_value = reserve_of(p, quote) * (ton_price if quote == "TON" else 1.0)
        liquidity = 2 * quote_value
        if coin not in best or liquidity > best[coin][0]:
            best[coin] = (liquidity, quote, p)

    routes = {}
    for coin, (_, quote, p) in best.items():
        routes[coin] = [p] if quote == "USDT" else [p, ton_usdt]
    return routes

def parse_dedust_pools(raw: bytes) -> dict:
    """JSON-ответ /v2/pools → маршруты. CPU-тяжёлое (~25 МБ), вызывается в отдельном потоке."""
    return build_dedust_routes(json.loads(raw))

async def fetch_dedust_rates(session: aiohttp.ClientSession) -> dict:
    """Скачивает полный список пулов DeDust и возвращает {coin: [pool, ...]} (путь coin → USDT)."""
    try:
        # ответ ~25 МБ (≈50k пулов), поэтому таймаут больше, чем у остальных запросов
        async with session.get("https://api.dedust.io/v2/pools", timeout=30) as resp:
            if resp.status != 200:
                logger.warning("DeDust /v2/pools: HTTP %s", resp.status)
                return {}
            raw = await resp.read()
        # разбор и выбор пулов — вне event loop, чтобы не блокировать остальные запросы
        return await asyncio.to_thread(parse_dedust_pools, raw)
    except Exception:
        logger.exception("DeDust /v2/pools fetch error")
    return {}

# ---------- лёгкое обновление резервов выбранных пулов ----------

TONCENTER_RUN_GET_METHOD = "https://toncenter.com/api/v2/runGetMethod"

async def fetch_pool_reserves(session: aiohttp.ClientSession, address: str,
                              api_key: str = "") -> tuple[int, int] | None:
    """Резервы пула DeDust (сырые единицы) через get-метод контракта get_reserves.

    Порядок резервов совпадает с порядком assets в ответе /v2/pools.
    """
    headers = {"X-API-Key": api_key} if api_key else {}
    payload = {"address": address, "method": "get_reserves", "stack": []}
    try:
        async with session.post(TONCENTER_RUN_GET_METHOD, json=payload, headers=headers, timeout=5) as resp:
            body = await resp.text()
            if resp.status != 200:
                logger.warning("toncenter get_reserves %s: HTTP %s, body: %s", address, resp.status, body[:300])
                return None
        result = json.loads(body)["result"]
        if result.get("exit_code") != 0:
            logger.warning("toncenter get_reserves %s: exit_code %s", address, result.get("exit_code"))
            return None
        (t0, v0), (t1, v1) = result["stack"][:2]
        if t0 != "num" or t1 != "num":
            return None
        return int(v0, 16), int(v1, 16)
    except Exception:
        logger.exception("toncenter get_reserves %s error", address)
    return None

def apply_reserves(routes: dict, reserves_by_address: dict,
                   fetched_at: float | dict | None = None) -> dict:
    """Новые маршруты с обновлёнными резервами; пулы без свежих данных остаются как были.

    fetched_at — unix-время получения резервов: одно на все пулы или {address: время}
    (по умолчанию — сейчас).
    """
    now = time.time()

    def stamp(addr: str) -> float:
        if isinstance(fetched_at, dict):
            return fetched_at.get(addr, now)
        return now if fetched_at is None else fetched_at

    updated = {}
    for route in routes.values():
        for pool in route:
            addr = pool.get("address")
            raw = reserves_by_address.get(addr)
            if addr in updated or not raw:
                continue
            c0, c1 = pool["assets"]
            r0, r1 = raw[0] / 10 ** DECIMALS[c0], raw[1] / 10 ** DECIMALS[c1]
            if r0 > 0 and r1 > 0:
                updated[addr] = {**pool, "reserves": (r0, r1), "reserves_at": stamp(addr)}
    return {
        coin: [updated.get(pool.get("address"), pool) for pool in route]
        for coin, route in routes.items()
    }

async def refresh_reserves(session: aiohttp.ClientSession, routes: dict, api_key: str = "") -> dict:
    addresses = list(dict.fromkeys(
        pool["address"] for route in routes.values() for pool in route if pool.get("address")
    ))
    # без API-ключа toncenter пропускает ~1 запрос/с — идём последовательно с паузой
    delay = 0.15 if api_key else 1.1
    reserves, fetched_at = {}, {}
    for i, addr in enumerate(addresses):
        if i:
            await asyncio.sleep(delay)
        raw = await fetch_pool_reserves(session, addr, api_key)
        if raw:
            reserves[addr] = raw
            fetched_at[addr] = time.time()  # у каждого пула своё время: опрос идёт секунды
    if len(reserves) < len(addresses):
        logger.warning("DeDust reserves: обновлено %d из %d пулов", len(reserves), len(addresses))
    return apply_reserves(routes, reserves, fetched_at)

# Список пулов (25 МБ) — раз в час; резервы выбранных пулов — раз в 20 с лёгкими запросами.
POOL_LIST_TTL = 3600.0
POOL_LIST_RETRY = 60.0  # после неудачной загрузки списка
RESERVES_TTL = 20.0

_dedust_state = {"routes": {}, "list_ts": float("-inf"), "reserves_ts": float("-inf")}
_dedust_list_lock = asyncio.Lock()
_reserves_task: asyncio.Task | None = None

def _toncenter_api_key() -> str:
    from app.config import settings  # локальный импорт: prices не зависит от конфигурации при импорте
    return getattr(settings, "TONCENTER_API_KEY", "") or ""

async def _reserves_job() -> None:
    routes_before = _dedust_state["routes"]
    _dedust_state["reserves_ts"] = time.monotonic()
    # своя сессия: сессия запроса закроется раньше, чем закончится фоновое обновление
    async with aiohttp.ClientSession() as session:
        routes = await refresh_reserves(session, routes_before, _toncenter_api_key())
    if _dedust_state["routes"] is routes_before:  # список за это время не перезагружался
        _dedust_state["routes"] = routes

def _schedule_reserves_refresh() -> None:
    global _reserves_task
    if _reserves_task is None or _reserves_task.done():
        _reserves_task = asyncio.create_task(_reserves_job())

async def get_dedust_routes(session: aiohttp.ClientSession) -> dict:
    """Маршруты DeDust. Резервы обновляются в фоне: запрос получает последние известные."""
    if time.monotonic() - _dedust_state["list_ts"] >= POOL_LIST_TTL:
        async with _dedust_list_lock:
            now = time.monotonic()
            if now - _dedust_state["list_ts"] >= POOL_LIST_TTL:
                routes = await fetch_dedust_rates(session)
                if routes:
                    # резервы из списка неизвестной свежести — сразу запускаем ончейн-обновление
                    _dedust_state.update(routes=routes, list_ts=now, reserves_ts=float("-inf"))
                    _schedule_reserves_refresh()
                else:
                    # не перекачивать 25 МБ на каждый запрос, если DeDust недоступен
                    _dedust_state["list_ts"] = now - POOL_LIST_TTL + POOL_LIST_RETRY
                return _dedust_state["routes"]

    if _dedust_state["routes"] and time.monotonic() - _dedust_state["reserves_ts"] >= RESERVES_TTL:
        _schedule_reserves_refresh()
    return _dedust_state["routes"]

# Газ сети TON в TON. STON.fi для свапа TON→USDT сообщает estimated_gas_consumption
# 0.045 TON; двухступенчатый маршрут DeDust (coin → TON → USDT) — два свапа.
GAS_TON_SWAP = 0.05
GAS_TON_MULTIHOP = 0.1
CEX_FEE = 0.001
WITHDRAW_FEE = 0.25

def gas_usdt(gas_ton: float, ton_price: float) -> float:
    return gas_ton * ton_price

def dedust_gas_ton(route: list) -> float:
    return GAS_TON_MULTIHOP if len(route) > 1 else GAS_TON_SWAP

def dedust_ton_price(dedust_routes: dict) -> float | None:
    """Спот TON/USDT из пула DeDust."""
    for pool in dedust_routes.get("TON", []):
        if set(pool["assets"]) == {"TON", "USDT"}:
            reserves = dict(zip(pool["assets"], pool["reserves"]))
            return reserves["USDT"] / reserves["TON"]
    return None

def pick_ton_price(cex_prices: dict, dedust_routes: dict) -> float | None:
    """Цена TON (GRAM) для пересчёта газа: CEX (GRAMUSDT, last), запасной вариант — пул TON/USDT на DeDust."""
    for exchange in ("bybit", "okx"):
        quote = cex_prices.get(exchange, {}).get("TON")
        if quote:
            return quote["last"]
    return dedust_ton_price(dedust_routes)

async def _skip() -> tuple[float, None]:
    return 0.0, None

async def _dex_coin_result(session: aiohttp.ClientSession, coin: str, cex_name: str | None,
                           cex_quote: dict | None, dedust_routes: dict, volume_usdt: float,
                           ton_price: float) -> dict:
    gas_ston = gas_usdt(GAS_TON_SWAP, ton_price)
    # Покупка на CEX — по ask, продажа на CEX — по bid
    has_cex = has_book(cex_quote)
    coins_from_cex = (volume_usdt * (1 - CEX_FEE) - WITHDRAW_FEE) / cex_quote["ask"] if has_cex else 0.0
    # Независимые симуляции STON.fi — параллельно
    (usdt_ston, router_sell), (coins_from_ston, router_buy) = await asyncio.gather(
        simulate_stonfi(session, coin, "USDT", coins_from_cex) if has_cex else _skip(),
        simulate_stonfi(session, "USDT", coin, volume_usdt - gas_ston),
    )
    # None = симуляция не удалась или нет котировки CEX: данных нет (а не убыток в весь объём)
    profit_cex_ston = (usdt_ston - gas_ston) - volume_usdt if usdt_ston else None
    profit_ston_cex = (
        (coins_from_ston * cex_quote["bid"]) * (1 - CEX_FEE) - volume_usdt
        if has_cex and coins_from_ston else None
    )

    # Свапы на DeDust считаются по x*y=k с комиссией пула (учитывают price impact)
    p1 = p2 = None
    router_back = None
    route = dedust_routes.get(coin)
    if route:
        gas_dedust = gas_usdt(dedust_gas_ton(route), ton_price)
        if coins_from_ston:
            usdt_dedust = dedust_swap(dedust_route_for(dedust_routes, coin, "sell"), coin, coins_from_ston)
            p1 = (usdt_dedust - gas_dedust) - volume_usdt
        coins_from_dedust = dedust_swap(dedust_route_for(dedust_routes, coin, "buy"), "USDT", volume_usdt - gas_dedust)
        if coins_from_dedust > 0:
            usdt_back_ston, router_back = await simulate_stonfi(session, coin, "USDT", coins_from_dedust)
            if usdt_back_ston:
                p2 = (usdt_back_ston - gas_ston) - volume_usdt

    options = [
        (p, label, router)
        for p, label, router in ((p1, "STON.fi → DeDust", router_buy), (p2, "DeDust → STON.fi", router_back))
        if p is not None
    ]
    if options:
        profit_dex_to_dex, dex_route, router_dex = max(options, key=lambda o: o[0])
    else:
        profit_dex_to_dex, dex_route, router_dex = None, "STON.fi ↔ DeDust", None

    route1_pct, route1_usdt = _profit_fields(profit_cex_ston, volume_usdt)
    route2_pct, route2_usdt = _profit_fields(profit_ston_cex, volume_usdt)
    route3_pct, route3_usdt = _profit_fields(profit_dex_to_dex, volume_usdt)
    cex_label = cex_name or "CEX"
    # Монета без листинга на CEX (X): CEX-маршрутов нет вовсе (label = None), только DEX↔DEX
    listed = is_cex_listed(coin)
    return {
        "type": "ton_dex",
        "coin": coin,
        "coin_label": coin_label(coin),
        "links": dex_links(coin),
        "cex_name": cex_label if listed else None,
        "cex_price": round(cex_quote["last"], 6) if cex_quote else None,
        "ston_price": round(volume_usdt / coins_from_ston, 6) if coins_from_ston else None,
        "route1_label": f"{cex_label} → STON.fi" if listed else None,
        "route1_pct": route1_pct,
        "route1_usdt": route1_usdt,
        "route2_label": f"STON.fi → {cex_label}" if listed else None,
        "route2_pct": route2_pct,
        "route2_usdt": route2_usdt,
        "route3_label": f"DEX ({dex_route})",
        "route3_pct": route3_pct,
        "route3_usdt": route3_usdt,
        # какой роутер STON.fi (v1/v2) дал лучший результат в маршруте; None — STON.fi не участвовал
        "route1_ston_router": router_sell if profit_cex_ston is not None else None,
        "route2_ston_router": router_buy if profit_ston_cex is not None else None,
        "route3_ston_router": router_dex,
        # unix-время самых старых резервов DeDust в маршруте; API превращает его в возраст
        "dedust_reserves_at": route_reserves_at(route) if route else None,
    }

def route_reserves_at(route: list) -> float | None:
    """Время самых старых резервов в маршруте; None, если хоть один пул неизвестной свежести."""
    stamps = [pool.get("reserves_at") for pool in route]
    if not stamps or any(ts is None for ts in stamps):
        return None
    return min(stamps)

def _profit_fields(profit: float | None, volume_usdt: float) -> tuple[float | None, float | None]:
    if profit is None:
        return None, None
    return round(profit / volume_usdt * 100, 2), round(profit, 2)

def _cex_cex_result(coin: str, bybit: dict, okx: dict, volume_usdt: float) -> dict:
    # Покупаем по ask одной биржи, продаём по bid другой
    coins_b = (volume_usdt * (1 - CEX_FEE) - 1.0) / bybit["ask"]
    profit_b_to_o = (coins_b * okx["bid"] * (1 - CEX_FEE)) - volume_usdt
    coins_o = (volume_usdt * (1 - CEX_FEE) - 1.0) / okx["ask"]
    profit_o_to_b = (coins_o * bybit["bid"] * (1 - CEX_FEE)) - volume_usdt
    return {
        "type": "cex_cex",
        "coin": coin,
        "coin_label": coin_label(coin),
        "cex_name": "Bybit / OKX",
        "cex_price": round(bybit["last"], 2),
        "ston_price": round(okx["last"], 2),
        "route1_label": "Bybit → OKX",
        "route1_pct": round((profit_b_to_o / volume_usdt) * 100, 2),
        "route1_usdt": round(profit_b_to_o, 2),
        "route2_label": "OKX → Bybit",
        "route2_pct": round((profit_o_to_b / volume_usdt) * 100, 2),
        "route2_usdt": round(profit_o_to_b, 2),
        "route3_label": None,
        "route3_pct": 0,
        "route3_usdt": 0,
    }

async def calculate_full_arbitrage(session: aiohttp.ClientSession, volume_usdt: float = 1000.0) -> list:
    cex_prices, dedust_routes = await asyncio.gather(
        fetch_cex_prices(session),
        get_dedust_routes(session),
    )

    ton_price = pick_ton_price(cex_prices, dedust_routes)
    if ton_price is None:
        logger.warning("Нет цены TON (ни CEX, ни DeDust) — DEX-маршруты не считаются: газ не пересчитать")

    tasks = []
    for coin in ALL_COINS:
        bybit = cex_prices.get("bybit", {}).get(coin)
        okx = cex_prices.get("okx", {}).get(coin)
        if coin in DEX_SUPPORTED_COINS:
            if ton_price is None:
                continue
            # Без котировки CEX (временно нет bid/ask) CEX-маршруты = null,
            # а DEX↔DEX всё равно считается
            if has_book(bybit):
                cex_name, quote = "Bybit", bybit
            elif has_book(okx):
                cex_name, quote = "OKX", okx
            else:
                cex_name, quote = None, None
            if quote is None and not dedust_routes.get(coin):
                continue
            tasks.append(_dex_coin_result(session, coin, cex_name, quote, dedust_routes, volume_usdt, ton_price))
        elif has_book(bybit) and has_book(okx):
            tasks.append(_as_coro(_cex_cex_result(coin, bybit, okx, volume_usdt)))

    # gather сохраняет порядок — результаты идут в порядке ALL_COINS
    return list(await asyncio.gather(*tasks))

async def _as_coro(value):
    return value
