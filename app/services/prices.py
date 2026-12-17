import asyncio
import base64
import binascii
from datetime import datetime, timezone
import hashlib
import hmac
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

def parse_book_levels(raw_levels: list) -> list[tuple[float, float]]:
    """Парсит уровни стакана [[price, size, ...], ...] → [(price, size), ...]."""
    levels = []
    for entry in raw_levels or []:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        price = _to_price(entry[0])
        size = _to_price(entry[1])
        if price is not None and size is not None:
            levels.append((price, size))
    return levels

def fill_buy_orderbook(asks: list[tuple[float, float]], usdt_amount: float) -> tuple[float, float] | None:
    """Покупка по стакану asks (по возрастанию цены) на сумму usdt_amount.

    Возвращает (куплено_монет, средняя_цена) или None, если глубина стакана меньше объёма.
    """
    if usdt_amount <= 0 or not asks:
        return None
    remaining = usdt_amount
    coins = 0.0
    for price, size in asks:
        if price <= 0 or size <= 0:
            continue
        level_usdt = price * size
        if remaining <= level_usdt:
            coins += remaining / price
            remaining = 0.0
            break
        coins += size
        remaining -= level_usdt
    if remaining > 1e-9 or coins <= 0:
        return None
    return coins, usdt_amount / coins

def fill_sell_orderbook(bids: list[tuple[float, float]], coin_amount: float) -> tuple[float, float] | None:
    """Продажа coin_amount по стакану bids (по убыванию цены).

    Возвращает (получено_usdt, средняя_цена) или None, если глубина стакана меньше объёма.
    """
    if coin_amount <= 0 or not bids:
        return None
    remaining = coin_amount
    usdt = 0.0
    for price, size in bids:
        if price <= 0 or size <= 0:
            continue
        if remaining <= size:
            usdt += remaining * price
            remaining = 0.0
            break
        usdt += size * price
        remaining -= size
    if remaining > 1e-9 or usdt <= 0:
        return None
    return usdt, usdt / coin_amount

async def _fetch_bybit_orderbook(session: aiohttp.ClientSession, coin: str) -> tuple[list, list] | None:
    cex_ticker = CEX_SYMBOLS.get(coin, coin)
    if not cex_ticker:
        return None
    url = f"https://api.bybit.com/v5/market/orderbook?category=spot&symbol={cex_ticker}USDT&limit=50"
    try:
        async with session.get(url, timeout=5) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            res = data.get("result") or {}
            return parse_book_levels(res.get("b")), parse_book_levels(res.get("a"))
    except Exception as e:
        logger.debug("Bybit orderbook %s error: %s", coin, e)
    return None

async def _fetch_okx_orderbook(session: aiohttp.ClientSession, coin: str) -> tuple[list, list] | None:
    cex_ticker = CEX_SYMBOLS.get(coin, coin)
    if not cex_ticker:
        return None
    url = f"https://www.okx.com/api/v5/market/books?instId={cex_ticker}-USDT&sz=50"
    try:
        async with session.get(url, timeout=5) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            items = data.get("data") or []
            if not items:
                return None
            book = items[0]
            return parse_book_levels(book.get("bids")), parse_book_levels(book.get("asks"))
    except Exception as e:
        logger.debug("OKX orderbook %s error: %s", coin, e)
    return None

async def attach_cex_orderbooks(session: aiohttp.ClientSession, cex_prices: dict) -> None:
    """Дозагружает L2-стаканы для монет, присутствующих в тикерах, и прикрепляет bids/asks к quote."""
    jobs = []
    for exchange, fetcher in (("bybit", _fetch_bybit_orderbook), ("okx", _fetch_okx_orderbook)):
        for coin, quote in cex_prices.get(exchange, {}).items():
            if has_book(quote):
                jobs.append((exchange, coin, fetcher(session, coin)))
    if not jobs:
        return
    results = await asyncio.gather(*(coro for _, _, coro in jobs), return_exceptions=True)
    for (exchange, coin, _), res in zip(jobs, results):
        if isinstance(res, tuple):
            bids, asks = res
            cex_prices[exchange][coin]["bids"] = bids
            cex_prices[exchange][coin]["asks"] = asks

# ---------- опциональный статус ввода/вывода и реальные комиссии вывода ----------

COIN_STATUS_TTL = 120.0
_coin_status_state = {
    "bybit": {},
    "okx": {},
    "bybit_ts": float("-inf"),
    "okx_ts": float("-inf"),
}
_CEX_TO_INTERNAL = {CEX_SYMBOLS.get(c, c): c for c in ALL_COINS if is_cex_listed(c)}

def _cex_api_credentials() -> dict:
    from app.config import settings
    return {
        "bybit_key": getattr(settings, "BYBIT_API_KEY", "") or "",
        "bybit_secret": getattr(settings, "BYBIT_API_SECRET", "") or "",
        "okx_key": getattr(settings, "OKX_API_KEY", "") or "",
        "okx_secret": getattr(settings, "OKX_API_SECRET", "") or "",
        "okx_passphrase": getattr(settings, "OKX_PASSPHRASE", "") or "",
    }

def _pick_chain_info(coin: str, chains: list[dict], *, ton_only: bool) -> dict | None:
    if not chains:
        return None
    if ton_only:
        ton_chains = [c for c in chains if "TON" in c["chain"].upper()]
        if not ton_chains:
            return None
        chains = ton_chains
    active = [c for c in chains if c["withdraw_open"] and c["deposit_open"] and c["withdraw_fee"] is not None]
    pool = active or [c for c in chains if c["withdraw_open"]] or chains
    return min(pool, key=lambda c: c["withdraw_fee"] if c["withdraw_fee"] is not None else float("inf"))

async def _fetch_bybit_coin_status(session: aiohttp.ClientSession, key: str, secret: str) -> dict:
    ts = str(int(time.time() * 1000))
    recv_win = "5000"
    sign = hmac.new(secret.encode(), f"{ts}{key}{recv_win}".encode(), hashlib.sha256).hexdigest()
    headers = {
        "X-BAPI-API-KEY": key,
        "X-BAPI-TIMESTAMP": ts,
        "X-BAPI-RECV-WINDOW": recv_win,
        "X-BAPI-SIGN": sign,
    }
    try:
        async with session.get("https://api.bybit.com/v5/asset/coin/query-info", headers=headers, timeout=5) as resp:
            if resp.status != 200:
                logger.warning("Bybit coin query-info: HTTP %s", resp.status)
                return {}
            data = await resp.json()
            if data.get("retCode") != 0:
                logger.warning("Bybit coin query-info retCode=%s: %s", data.get("retCode"), data.get("retMsg"))
                return {}
            statuses = {}
            for row in (data.get("result") or {}).get("rows") or []:
                coin = _CEX_TO_INTERNAL.get(row.get("coin"))
                if not coin:
                    continue
                parsed = []
                for ch in row.get("chains") or []:
                    fee_raw = ch.get("withdrawFee")
                    try:
                        fee = float(fee_raw) if fee_raw not in (None, "") else None
                    except (TypeError, ValueError):
                        fee = None
                    parsed.append({
                        "chain": f"{ch.get('chain', '')} {ch.get('chainType', '')}",
                        "deposit_open": ch.get("chainDeposit") == "1",
                        "withdraw_open": ch.get("chainWithdraw") == "1",
                        "withdraw_fee": fee,
                    })
                picked = _pick_chain_info(coin, parsed, ton_only=(coin in DEX_SUPPORTED_COINS))
                if picked:
                    statuses[coin] = picked
            return statuses
    except Exception as e:
        logger.warning("Bybit coin query-info error: %s", e)
    return {}

async def _fetch_okx_coin_status(session: aiohttp.ClientSession, key: str, secret: str, passphrase: str) -> dict:
    ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    path = "/api/v5/asset/currencies"
    sign = base64.b64encode(hmac.new(secret.encode(), f"{ts}GET{path}".encode(), hashlib.sha256).digest()).decode()
    headers = {
        "OK-ACCESS-KEY": key,
        "OK-ACCESS-SIGN": sign,
        "OK-ACCESS-TIMESTAMP": ts,
        "OK-ACCESS-PASSPHRASE": passphrase,
    }
    try:
        async with session.get(f"https://www.okx.com{path}", headers=headers, timeout=5) as resp:
            if resp.status != 200:
                logger.warning("OKX asset/currencies: HTTP %s", resp.status)
                return {}
            data = await resp.json()
            if data.get("code") != "0":
                logger.warning("OKX asset/currencies code=%s: %s", data.get("code"), data.get("msg"))
                return {}
            grouped: dict[str, list[dict]] = {}
            for ch in data.get("data") or []:
                coin = _CEX_TO_INTERNAL.get(ch.get("ccy"))
                if not coin:
                    continue
                fee_raw = ch.get("minFee")
                try:
                    fee = float(fee_raw) if fee_raw not in (None, "") else None
                except (TypeError, ValueError):
                    fee = None
                grouped.setdefault(coin, []).append({
                    "chain": ch.get("chain") or "",
                    "deposit_open": bool(ch.get("canDep")),
                    "withdraw_open": bool(ch.get("canWd")),
                    "withdraw_fee": fee,
                })
            statuses = {}
            for coin, chains in grouped.items():
                picked = _pick_chain_info(coin, chains, ton_only=(coin in DEX_SUPPORTED_COINS))
                if picked:
                    statuses[coin] = picked
            return statuses
    except Exception as e:
        logger.warning("OKX asset/currencies error: %s", e)
    return {}

async def get_cex_coin_statuses(session: aiohttp.ClientSession) -> dict:
    """{"bybit": {coin: info}, "okx": {coin: info}} с кэшем на 120 с (пусто, если ключи не заданы)."""
    creds = _cex_api_credentials()
    now = time.monotonic()
    tasks = {}
    if creds["bybit_key"] and creds["bybit_secret"] and now - _coin_status_state["bybit_ts"] >= COIN_STATUS_TTL:
        tasks["bybit"] = _fetch_bybit_coin_status(session, creds["bybit_key"], creds["bybit_secret"])
    if creds["okx_key"] and creds["okx_secret"] and creds["okx_passphrase"] and now - _coin_status_state["okx_ts"] >= COIN_STATUS_TTL:
        tasks["okx"] = _fetch_okx_coin_status(session, creds["okx_key"], creds["okx_secret"], creds["okx_passphrase"])
    if tasks:
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        for ex, res in zip(tasks, results):
            if isinstance(res, dict) and res:
                _coin_status_state[ex] = res
                _coin_status_state[f"{ex}_ts"] = time.monotonic()
    return {"bybit": _coin_status_state["bybit"], "okx": _coin_status_state["okx"]}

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

# ---------- Swap.coffee DEX-агрегатор и сборка транзакций ----------

SWAP_COFFEE_API = "https://backend.swap.coffee"

def _swap_coffee_api_key() -> str:
    from app.config import settings
    return getattr(settings, "SWAP_COFFEE_API_KEY", "") or ""

def _swap_coffee_headers() -> dict:
    headers = {"Content-Type": "application/json"}
    key = _swap_coffee_api_key()
    if key:
        headers["X-Api-Key"] = key
    return headers

def swap_coffee_token(coin: str) -> dict:
    return {
        "blockchain": "ton",
        "address": "native" if coin == "TON" else TON_JETTONS[coin],
    }

async def simulate_swap_coffee(session: aiohttp.ClientSession | None, offer_coin: str, ask_coin: str,
                               amount: float) -> dict | None:
    """Строит оптимальный мульти-DEX маршрут через Swap.coffee /v1/route (единицы — человеческие)."""
    if session is None or amount <= 0 or offer_coin not in TON_JETTONS or ask_coin not in TON_JETTONS:
        return None
    payload = {
        "input_token": swap_coffee_token(offer_coin),
        "output_token": swap_coffee_token(ask_coin),
        "input_amount": float(amount),
    }
    try:
        async with session.post(f"{SWAP_COFFEE_API}/v1/route", json=payload,
                                headers=_swap_coffee_headers(), timeout=5) as resp:
            if resp.status != 200:
                logger.debug("Swap.coffee /v1/route %s→%s: HTTP %s", offer_coin, ask_coin, resp.status)
                return None
            data = await resp.json()
            out_amount = float(data.get("output_amount") or 0)
            if out_amount <= 0 or not data.get("paths"):
                return None
            return {
                "output_amount": out_amount,
                "recommended_gas": float(data.get("recommended_gas") or GAS_TON_SWAP),
                "price_impact": float(data.get("price_impact") or 0.0),
                "paths": data["paths"],
            }
    except Exception as e:
        logger.debug("Swap.coffee /v1/route %s→%s error: %s", offer_coin, ask_coin, e)
    return None

async def build_swap_coffee_transactions(session: aiohttp.ClientSession, offer_coin: str, ask_coin: str,
                                         amount: float, sender_address: str,
                                         slippage: float = 0.01) -> dict | None:
    """Строит маршрут и готовые сообщения TonConnect через Swap.coffee /v2/route/transactions."""
    route = await simulate_swap_coffee(session, offer_coin, ask_coin, amount)
    if not route:
        return None
    tx_payload = {
        "sender_address": sender_address,
        "slippage": slippage,
        "paths": route["paths"],
    }
    try:
        async with session.post(f"{SWAP_COFFEE_API}/v2/route/transactions", json=tx_payload,
                                headers=_swap_coffee_headers(), timeout=8) as resp:
            if resp.status != 200:
                body = await resp.text()
                logger.warning("Swap.coffee /v2/route/transactions HTTP %s: %s", resp.status, body[:300])
                return None
            data = await resp.json()
    except Exception:
        logger.exception("Swap.coffee /v2/route/transactions error")
        return None

    messages = []
    for tx in data.get("transactions") or []:
        msg = {
            "address": tx["address"],
            "amount": str(tx["value"]),
            "payload": tx["cell"],
        }
        if tx.get("stateInit"):
            msg["stateInit"] = tx["stateInit"]
        messages.append(msg)
    if not messages:
        return None
    return {
        "route_id": data.get("route_id"),
        "output_amount": route["output_amount"],
        "recommended_gas": route["recommended_gas"],
        "price_impact": route["price_impact"],
        "messages": messages,
    }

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

async def shutdown_dedust_tasks() -> None:
    """Отменяет фоновую задачу обновления резервов DeDust при остановке приложения."""
    global _reserves_task
    if _reserves_task is not None and not _reserves_task.done():
        _reserves_task.cancel()
        await asyncio.gather(_reserves_task, return_exceptions=True)
    _reserves_task = None

async def _reserves_job() -> None:
    routes_before = _dedust_state["routes"]
    _dedust_state["reserves_ts"] = time.monotonic()
    try:
        # своя сессия: сессия запроса закроется раньше, чем закончится фоновое обновление
        async with aiohttp.ClientSession() as session:
            routes = await refresh_reserves(session, routes_before, _toncenter_api_key())
        if _dedust_state["routes"] is routes_before:  # список за это время не перезагружался
            _dedust_state["routes"] = routes
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("DeDust reserves background job error")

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

def _round_price(price: float) -> float:
    """Округление цены: для дешёвых токенов (< $0.01) сохраняем 8 знаков."""
    return round(price, 6 if price >= 0.01 else 8)

def _buy_on_cex(quote: dict, volume_usdt: float, withdraw_fee_coins: float | None = None,
                fallback_withdraw_usdt: float = WITHDRAW_FEE) -> tuple[float, bool]:
    """Покупка монеты на CEX с учётом L2-стакана (если загружен) и комиссий.

    Возвращает (монет_после_вывода, мало_ликвидности_в_стакане).
    """
    gross_usdt = volume_usdt * (1 - CEX_FEE)
    spend_usdt = gross_usdt if withdraw_fee_coins is not None else max(0.0, gross_usdt - fallback_withdraw_usdt)
    if spend_usdt <= 0:
        return 0.0, False
    if "asks" in quote:
        filled = fill_buy_orderbook(quote["asks"], spend_usdt)
        if filled is None:
            return 0.0, True
        coins = filled[0]
    else:
        coins = spend_usdt / quote["ask"]
    if withdraw_fee_coins is not None:
        coins = max(0.0, coins - withdraw_fee_coins)
    return coins, False

def _sell_on_cex(quote: dict, coins_amount: float) -> tuple[float | None, bool]:
    """Продажа монеты на CEX с учётом L2-стакана (если загружен) и торговой комиссии.

    Возвращает (usdt_после_комиссии, мало_ликвидности_в_стакане).
    """
    if coins_amount <= 0:
        return None, False
    if "bids" in quote:
        filled = fill_sell_orderbook(quote["bids"], coins_amount)
        if filled is None:
            return None, True
        usdt_gross = filled[0]
    else:
        usdt_gross = coins_amount * quote["bid"]
    return usdt_gross * (1 - CEX_FEE), False

async def _dex_coin_result(session: aiohttp.ClientSession, coin: str, cex_name: str | None,
                           cex_quote: dict | None, dedust_routes: dict, volume_usdt: float,
                           ton_price: float, *, cex_quotes: dict[str, dict | None] | None = None,
                           coin_statuses: dict[str, dict | None] | None = None,
                           use_aggregator: bool = False) -> dict:
    gas_ston = gas_usdt(GAS_TON_SWAP, ton_price)
    if cex_quotes is not None:
        valid_cex = [(name, q) for name, q in cex_quotes.items() if has_book(q)]
    elif has_book(cex_quote):
        valid_cex = [(cex_name or "CEX", cex_quote)]
    else:
        valid_cex = []

    statuses = coin_statuses or {}
    # Оцениваем покупку на каждой бирже по стакану и комиссии вывода, предпочитая открытый вывод
    buy_candidates = []
    for name, q in valid_cex:
        st = statuses.get(name) or {}
        wd_open = st.get("withdraw_open", True)
        wd_fee = st.get("withdraw_fee") if st else None
        coins, depth_short = _buy_on_cex(q, volume_usdt, withdraw_fee_coins=wd_fee)
        buy_candidates.append((wd_open, coins, depth_short, name, q))

    if buy_candidates:
        open_buys = [c for c in buy_candidates if c[0] and not c[2] and c[1] > 0]
        pool_buys = open_buys or [c for c in buy_candidates if not c[2] and c[1] > 0] or buy_candidates
        buy_wd_open, coins_from_cex, buy_depth_short, buy_cex_name, buy_quote = max(pool_buys, key=lambda c: c[1])
        route1_suspended = not buy_wd_open
    else:
        buy_cex_name, buy_quote = cex_name or "CEX", None
        coins_from_cex, buy_depth_short, route1_suspended = 0.0, False, False

    effective_ston_in = max(0.0, volume_usdt - gas_ston)

    async def _no_agg():
        return None

    # Независимые симуляции STON.fi (и Swap.coffee при наличии ключа) — параллельно
    (usdt_ston, router_sell), (coins_from_ston, router_buy), agg_sell, agg_buy = await asyncio.gather(
        simulate_stonfi(session, coin, "USDT", coins_from_cex) if coins_from_cex > 0 else _skip(),
        simulate_stonfi(session, "USDT", coin, effective_ston_in),
        simulate_swap_coffee(session, coin, "USDT", coins_from_cex) if use_aggregator and coins_from_cex > 0 else _no_agg(),
        simulate_swap_coffee(session, "USDT", coin, effective_ston_in) if use_aggregator and effective_ston_in > 0 else _no_agg(),
    )
    # None = симуляция не удалась или нет котировки CEX: данных нет (а не убыток в весь объём)
    profit_cex_ston = (usdt_ston - gas_ston) - volume_usdt if usdt_ston else None
    route1_dex = "STON.fi"
    if agg_sell:
        agg_profit_sell = (agg_sell["output_amount"] - gas_usdt(agg_sell["recommended_gas"], ton_price)) - volume_usdt
        if profit_cex_ston is None or agg_profit_sell > profit_cex_ston:
            profit_cex_ston = agg_profit_sell
            route1_dex = "Swap.coffee"

    # Оцениваем продажу coins_from_ston на каждой бирже по стакану, предпочитая открытый депозит
    sell_candidates = []
    for name, q in valid_cex:
        st = statuses.get(name) or {}
        dep_open = st.get("deposit_open", True)
        usdt_net, depth_short = _sell_on_cex(q, coins_from_ston) if coins_from_ston else (None, False)
        sell_candidates.append((dep_open, usdt_net, depth_short, name, q))

    if sell_candidates and coins_from_ston:
        open_sells = [c for c in sell_candidates if c[0] and c[1] is not None]
        pool_sells = open_sells or [c for c in sell_candidates if c[1] is not None] or sell_candidates
        sell_dep_open, usdt_from_cex, sell_depth_short, sell_cex_name, sell_quote = max(
            pool_sells, key=lambda c: c[1] if c[1] is not None else float("-inf")
        )
        profit_ston_cex = (usdt_from_cex - volume_usdt) if usdt_from_cex is not None else None
        route2_suspended = not sell_dep_open
    else:
        sell_cex_name, sell_quote = (max(valid_cex, key=lambda item: item[1]["bid"]) if valid_cex else (cex_name or "CEX", None))
        profit_ston_cex, sell_depth_short, route2_suspended = None, False, False

    route2_dex = "STON.fi"
    if agg_buy and valid_cex:
        agg_coins = agg_buy["output_amount"]
        agg_sell_cands = []
        for name, q in valid_cex:
            st = statuses.get(name) or {}
            dep_open = st.get("deposit_open", True)
            u_net, d_short = _sell_on_cex(q, agg_coins)
            agg_sell_cands.append((dep_open, u_net, d_short, name))
        open_agg = [c for c in agg_sell_cands if c[0] and c[1] is not None]
        pool_agg = open_agg or [c for c in agg_sell_cands if c[1] is not None]
        if pool_agg:
            agg_dep_open, agg_usdt, _, agg_sell_name = max(pool_agg, key=lambda c: c[1])
            gas_diff = gas_usdt(agg_buy["recommended_gas"], ton_price) - gas_ston
            agg_profit_buy = (agg_usdt - gas_diff) - volume_usdt
            if profit_ston_cex is None or agg_profit_buy > profit_ston_cex:
                profit_ston_cex = agg_profit_buy
                sell_cex_name = agg_sell_name
                sell_depth_short = False
                route2_suspended = not agg_dep_open
                route2_dex = "Swap.coffee"

    # Свапы на DeDust считаются по x*y=k с комиссией пула (учитывают price impact)
    p1 = p2 = None
    router_back = None
    route = dedust_routes.get(coin)
    if route:
        gas_dedust = gas_usdt(dedust_gas_ton(route), ton_price)
        if coins_from_ston:
            usdt_dedust = dedust_swap(dedust_route_for(dedust_routes, coin, "sell"), coin, coins_from_ston)
            p1 = (usdt_dedust - gas_dedust) - volume_usdt
        effective_dedust_in = max(0.0, volume_usdt - gas_dedust)
        coins_from_dedust = (
            dedust_swap(dedust_route_for(dedust_routes, coin, "buy"), "USDT", effective_dedust_in)
            if effective_dedust_in > 0 else 0.0
        )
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

    if valid_cex:
        if profit_cex_ston is not None and (profit_ston_cex is None or profit_cex_ston >= profit_ston_cex):
            header_cex_name, header_quote = buy_cex_name, buy_quote
        elif profit_ston_cex is not None:
            header_cex_name, header_quote = sell_cex_name, sell_quote
        else:
            header_cex_name, header_quote = valid_cex[0]
    else:
        header_cex_name, header_quote = cex_name or "CEX", cex_quote

    # Монета без листинга на CEX (X): CEX-маршрутов нет вовсе (label = None), только DEX↔DEX
    listed = is_cex_listed(coin)
    return {
        "type": "ton_dex",
        "coin": coin,
        "coin_label": coin_label(coin),
        "links": dex_links(coin),
        "cex_name": header_cex_name if listed else None,
        "cex_price": _round_price(header_quote["last"]) if header_quote else None,
        "ston_price": _round_price(effective_ston_in / coins_from_ston) if coins_from_ston and effective_ston_in > 0 else None,
        "route1_label": f"{buy_cex_name} → {route1_dex}" if listed else None,
        "route1_pct": route1_pct,
        "route1_usdt": route1_usdt,
        "route1_depth_short": buy_depth_short if listed else False,
        "route1_suspended": route1_suspended if listed else False,
        "route2_label": f"{route2_dex} → {sell_cex_name}" if listed else None,
        "route2_pct": route2_pct,
        "route2_usdt": route2_usdt,
        "route2_depth_short": sell_depth_short if listed else False,
        "route2_suspended": route2_suspended if listed else False,
        "route3_label": f"DEX ({dex_route})",
        "route3_pct": route3_pct,
        "route3_usdt": route3_usdt,
        # какой роутер STON.fi (v1/v2) дал лучший результат в маршруте; None — STON.fi не участвовал
        "route1_ston_router": router_sell if profit_cex_ston is not None and route1_dex == "STON.fi" else None,
        "route2_ston_router": router_buy if profit_ston_cex is not None and route2_dex == "STON.fi" else None,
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

def _cex_cex_leg(buy_quote: dict, sell_quote: dict, volume_usdt: float,
                 buy_status: dict | None = None, sell_status: dict | None = None) -> tuple[float | None, bool, bool]:
    """Считает прибыль CEX_A → CEX_B: (profit_usdt, depth_short, suspended)."""
    b_st = buy_status or {}
    s_st = sell_status or {}
    suspended = (not b_st.get("withdraw_open", True)) or (not s_st.get("deposit_open", True))
    wd_fee = b_st.get("withdraw_fee") if b_st else None
    coins, buy_short = _buy_on_cex(buy_quote, volume_usdt, withdraw_fee_coins=wd_fee, fallback_withdraw_usdt=1.0)
    if buy_short:
        return None, True, suspended
    if coins <= 0:
        return -volume_usdt, False, suspended
    usdt_out, sell_short = _sell_on_cex(sell_quote, coins)
    if sell_short or usdt_out is None:
        return None, True, suspended
    return usdt_out - volume_usdt, False, suspended

def _cex_cex_result(coin: str, bybit: dict, okx: dict, volume_usdt: float,
                    *, bybit_status: dict | None = None, okx_status: dict | None = None) -> dict:
    profit_b_to_o, short_b_to_o, susp_b_to_o = _cex_cex_leg(bybit, okx, volume_usdt, bybit_status, okx_status)
    profit_o_to_b, short_o_to_b, susp_o_to_b = _cex_cex_leg(okx, bybit, volume_usdt, okx_status, bybit_status)
    r1_pct, r1_usdt = _profit_fields(profit_b_to_o, volume_usdt)
    r2_pct, r2_usdt = _profit_fields(profit_o_to_b, volume_usdt)
    return {
        "type": "cex_cex",
        "coin": coin,
        "coin_label": coin_label(coin),
        "cex_name": "Bybit / OKX",
        "cex_price": round(bybit["last"], 2),
        "ston_price": round(okx["last"], 2),
        "route1_label": "Bybit → OKX",
        "route1_pct": r1_pct,
        "route1_usdt": r1_usdt,
        "route1_depth_short": short_b_to_o,
        "route1_suspended": susp_b_to_o,
        "route2_label": "OKX → Bybit",
        "route2_pct": r2_pct,
        "route2_usdt": r2_usdt,
        "route2_depth_short": short_o_to_b,
        "route2_suspended": susp_o_to_b,
        "route3_label": None,
        "route3_pct": None,
        "route3_usdt": None,
    }

async def calculate_full_arbitrage(session: aiohttp.ClientSession, volume_usdt: float = 1000.0) -> list:
    cex_prices, dedust_routes, coin_statuses = await asyncio.gather(
        fetch_cex_prices(session),
        get_dedust_routes(session),
        get_cex_coin_statuses(session),
    )
    await attach_cex_orderbooks(session, cex_prices)

    ton_price = pick_ton_price(cex_prices, dedust_routes)
    if ton_price is None:
        logger.warning("Нет цены TON (ни CEX, ни DeDust) — DEX-маршруты не считаются: газ не пересчитать")

    use_agg = bool(_swap_coffee_api_key())
    tasks = []
    for coin in ALL_COINS:
        bybit = cex_prices.get("bybit", {}).get(coin)
        okx = cex_prices.get("okx", {}).get(coin)
        bybit_st = coin_statuses.get("bybit", {}).get(coin)
        okx_st = coin_statuses.get("okx", {}).get(coin)
        if coin in DEX_SUPPORTED_COINS:
            if ton_price is None:
                continue
            cex_quotes = {"Bybit": bybit, "OKX": okx}
            # Без котировок CEX (временно нет bid/ask) CEX-маршруты = null,
            # а DEX↔DEX всё равно считается
            if not any(has_book(q) for q in cex_quotes.values()) and not dedust_routes.get(coin):
                continue
            tasks.append(_dex_coin_result(
                session, coin, None, None, dedust_routes, volume_usdt, ton_price,
                cex_quotes=cex_quotes,
                coin_statuses={"Bybit": bybit_st, "OKX": okx_st},
                use_aggregator=use_agg,
            ))
        elif has_book(bybit) and has_book(okx):
            tasks.append(_as_coro(_cex_cex_result(
                coin, bybit, okx, volume_usdt, bybit_status=bybit_st, okx_status=okx_st
            )))

    # gather сохраняет порядок — результаты идут в порядке ALL_COINS
    return list(await asyncio.gather(*tasks))

async def _as_coro(value):
    return value
