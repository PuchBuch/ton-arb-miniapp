"""Ссылки ↗ STON.fi / ↗ DeDust: жетоны — по адресам контрактов, нативный актив — по формату DEX."""
from urllib.parse import parse_qs, urlparse

import pytest

from app.services.prices import DEX_SUPPORTED_COINS, TON_JETTONS, dex_links

USDT = TON_JETTONS["USDT"]
JETTONS = [c for c in DEX_SUPPORTED_COINS if c != "TON"]


def ston_params(url):
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.netloc, parsed.path) == ("https", "app.ston.fi", "/swap")
    return {k: v[0] for k, v in parse_qs(parsed.query).items()}


def dedust_path(url):
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.netloc) == ("https", "dedust.io")
    _, swap, from_id, to_id = parsed.path.split("/")
    assert swap == "swap"
    return from_id, to_id


@pytest.mark.parametrize("coin", JETTONS)
def test_jettons_linked_by_contract_address(coin):
    links = dex_links(coin)
    params = ston_params(links["stonfi"])
    assert params["ft"] == USDT and params["tt"] == TON_JETTONS[coin]
    assert dedust_path(links["dedust"]) == (USDT, TON_JETTONS[coin])


@pytest.mark.parametrize("coin", JETTONS + ["TON"])
def test_no_ticker_in_links(coin):
    """Тикер жетона нигде не используется как идентификатор (USDT — тоже адресом)."""
    links = dex_links(coin)
    ids = list(ston_params(links["stonfi"]).values()) + list(dedust_path(links["dedust"]))
    assert "USDT" not in ids
    if coin != "TON":
        assert coin not in ids


def test_native_uses_each_dex_format():
    links = dex_links("TON")
    assert ston_params(links["stonfi"])["tt"] == "GRAM"   # STON.fi: default_symbol нативного актива
    assert dedust_path(links["dedust"])[1] == "TON"       # DeDust: metadata.symbol нативного актива
