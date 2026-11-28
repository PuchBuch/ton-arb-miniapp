"""Ссылки ↗ STON.fi / ↗ DeDust (форматы проверены вручную 28.11.2026).

Жетоны — по адресам контрактов из TON_JETTONS; нативный GRAM (ex-TON) — тикером GRAM.
"""
from urllib.parse import parse_qs, urlparse

import pytest

from app.services.prices import DEX_SUPPORTED_COINS, TON_JETTONS, dex_links

USDT = TON_JETTONS["USDT"]


def ston_params(url: str) -> dict:
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.netloc, parsed.path) == ("https", "app.ston.fi", "/swap")
    params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert params["chartVisible"] == "false"
    return params


def dedust_pair(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.netloc) == ("https", "dedust.io")
    _, swap, from_id, to_id = parsed.path.split("/")
    assert swap == "swap" and not parsed.query
    return from_id, to_id


@pytest.mark.parametrize("coin", DEX_SUPPORTED_COINS)
def test_links_use_contract_addresses_except_native(coin):
    links = dex_links(coin)
    ston = ston_params(links["stonfi"])
    dedust = dedust_pair(links["dedust"])

    # STON.fi: USDT всегда адресом — с ft по тикеру STON.fi теряет ft при редиректе
    assert ston["ft"] == USDT

    if coin == "TON":  # нативный GRAM (ex-TON): адреса-жетона нет
        assert ston["tt"] == "GRAM"
        assert dedust == ("USDT", "GRAM")
    else:
        assert ston["tt"] == TON_JETTONS[coin]
        assert dedust == (USDT, TON_JETTONS[coin])
        # тикер жетона как идентификатор не используется
        assert coin not in (ston["tt"], *dedust)


def test_exact_urls():
    assert dex_links("NOT") == {
        "stonfi": f"https://app.ston.fi/swap?chartVisible=false&ft={USDT}&tt={TON_JETTONS['NOT']}",
        "dedust": f"https://dedust.io/swap/{USDT}/{TON_JETTONS['NOT']}",
    }
    assert dex_links("TON") == {
        "stonfi": f"https://app.ston.fi/swap?chartVisible=false&ft={USDT}&tt=GRAM",
        "dedust": "https://dedust.io/swap/USDT/GRAM",
    }
