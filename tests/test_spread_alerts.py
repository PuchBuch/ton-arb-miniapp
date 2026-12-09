"""Спред-алерты: валидация, лимит БД, выбор маршрута, пропуск закрытых сетей и cooldown."""
import asyncio

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from pydantic import ValidationError

import app.services.alerts as A
from app.database import (
    MAX_ALERTS_PER_USER,
    add_spread_alert,
    get_all_spread_alerts,
    get_user_spread_alerts,
    init_db,
)
from app.main import CreateSpreadAlertBody
from app.services.prices import ALL_COINS


def body(**overrides):
    data = {"coin": "NOT", "min_pct": 1.5, "volume": 1000}
    data.update(overrides)
    return CreateSpreadAlertBody(**data)


@pytest.mark.parametrize("coin", ALL_COINS)
def test_all_coins_including_x_accepted_for_spread_alerts(coin):
    assert body(coin=coin).coin == coin


@pytest.mark.parametrize("bad", [
    {"min_pct": 0.05},
    {"min_pct": 51},
    {"volume": 49},
    {"volume": 1_000_001},
    {"coin": "DOGE"},
])
def test_spread_alert_validation_rejects_out_of_bounds(bad):
    with pytest.raises(ValidationError):
        body(**bad)


def test_spread_alert_limit_holds_under_concurrency(db_path):
    async def scenario():
        await init_db()
        results = await asyncio.gather(*[add_spread_alert(7, "X", 1.0, 500) for _ in range(30)])
        return sum(results), len(await get_user_spread_alerts(7))

    accepted, stored = asyncio.run(scenario())
    assert accepted == stored == MAX_ALERTS_PER_USER


class FakeBot:
    def __init__(self, fail_chat=None, raise_forbidden=False):
        self.sent = []
        self.fail_chat = fail_chat
        self.raise_forbidden = raise_forbidden

    async def send_message(self, chat_id, text, **kwargs):
        if chat_id == self.fail_chat:
            if self.raise_forbidden:
                raise TelegramForbiddenError(
                    method=SendMessage(chat_id=chat_id, text=text),
                    message="Forbidden: bot was blocked by the user",
                )
            raise RuntimeError("transient network error")
        self.sent.append((chat_id, text))


def test_process_spread_alerts_picks_best_non_suspended_route_and_buckets(monkeypatch):
    rules = [
        {"id": 1, "chat_id": 10, "coin": "NOT", "min_pct": 1.5, "volume": 1010, "last_alert": 0},
        {"id": 2, "chat_id": 20, "coin": "X", "min_pct": 2.0, "volume": 1020, "last_alert": 0},
    ]
    updated = []
    calc_volumes = []

    async def fake_get_all():
        return rules

    async def fake_update(alert_id, ts):
        updated.append(alert_id)

    async def fake_calc(session, volume_usdt):
        calc_volumes.append(volume_usdt)
        return [
            {
                "coin": "NOT",
                "route1_label": "Bybit → STON.fi",
                "route1_pct": 4.0,
                "route1_usdt": 40.0,
                "route1_suspended": True,   # закрыт вывод — должен игнорироваться
                "route2_label": "STON.fi → OKX",
                "route2_pct": 1.8,
                "route2_usdt": 18.0,
                "route2_suspended": False,
                "route3_label": "DEX (STON.fi → DeDust)",
                "route3_pct": 0.5,
                "route3_usdt": 5.0,
            },
            {
                "coin": "X",
                "route1_label": None, "route1_pct": None, "route1_usdt": None,
                "route2_label": None, "route2_pct": None, "route2_usdt": None,
                "route3_label": "DEX (DeDust → STON.fi)",
                "route3_pct": 1.2,  # ниже min_pct=2.0
                "route3_usdt": 12.0,
            },
        ]

    monkeypatch.setattr(A, "get_all_spread_alerts", fake_get_all)
    monkeypatch.setattr(A, "update_last_spread_alert", fake_update)

    bot = FakeBot()
    asyncio.run(A.process_spread_alerts(bot, None, calc_fn=fake_calc))
    assert calc_volumes == [1000.0]  # оба правила 1010 и 1020 попали в один бакет 1000
    assert updated == [1]
    assert len(bot.sent) == 1
    assert bot.sent[0][0] == 10
    assert "STON.fi → OKX" in bot.sent[0][1]
    assert "+1.80%" in bot.sent[0][1]


def test_spread_alert_forbidden_deletes_rules_and_transient_keeps_cooldown(db_path, monkeypatch):
    async def scenario():
        await init_db()
        await add_spread_alert(10, "NOT", 1.0, 1000)
        await add_spread_alert(20, "NOT", 1.0, 1000)

        async def fake_calc(session, volume_usdt):
            return [{
                "coin": "NOT",
                "route1_label": "Bybit → STON.fi",
                "route1_pct": 2.5,
                "route1_usdt": 25.0,
                "route2_label": None, "route2_pct": None, "route2_usdt": None,
                "route3_label": None, "route3_pct": None, "route3_usdt": None,
            }]

        monkeypatch.setattr(A, "get_all_spread_alerts", get_all_spread_alerts)
        bot = FakeBot(fail_chat=10, raise_forbidden=True)
        await A.process_spread_alerts(bot, None, calc_fn=fake_calc)
        rem_10 = await get_user_spread_alerts(10)
        rem_20 = await get_user_spread_alerts(20)

        # Проверка, что при временной ошибке last_alert не обновился
        await add_spread_alert(30, "NOT", 1.0, 1000)
        flaky = FakeBot(fail_chat=30, raise_forbidden=False)
        await A.process_spread_alerts(flaky, None, calc_fn=fake_calc)
        all_rows = await get_all_spread_alerts()
        row_30 = [r for r in all_rows if r["chat_id"] == 30][0]
        return rem_10, rem_20, row_30["last_alert"]

    rem_10, rem_20, last_30 = asyncio.run(scenario())
    assert rem_10 == []
    assert len(rem_20) == 1
    assert last_30 == 0
