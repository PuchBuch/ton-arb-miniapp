import json
import time

import pytest
from fastapi import HTTPException

from app.security import INIT_DATA_MAX_AGE, verify_telegram_init_data
from conftest import default_fields, make_init_data


def assert_rejected(init_data: str, status: int):
    with pytest.raises(HTTPException) as exc:
        verify_telegram_init_data(init_data)
    assert exc.value.status_code == status


def test_valid_init_data_returns_user():
    user = verify_telegram_init_data(make_init_data(default_fields()))
    assert user["id"] == 42
    assert user["first_name"] == "Test"


def test_missing_init_data():
    assert_rejected("", 401)


def test_missing_hash():
    assert_rejected("auth_date=1&user=%7B%7D", 401)


def test_tampered_data_rejected():
    init_data = make_init_data(default_fields())
    tampered = init_data.replace("42", "43")
    assert_rejected(tampered, 403)


def test_wrong_bot_token_rejected():
    assert_rejected(make_init_data(default_fields(), token="999:OTHER"), 403)


def test_expired_auth_date_rejected():
    old = str(int(time.time()) - INIT_DATA_MAX_AGE - 60)
    assert_rejected(make_init_data(default_fields(auth_date=old)), 401)


def test_auth_date_just_within_24h_accepted():
    recent = str(int(time.time()) - INIT_DATA_MAX_AGE + 60)
    assert verify_telegram_init_data(make_init_data(default_fields(auth_date=recent)))["id"] == 42


def test_missing_auth_date_rejected():
    assert_rejected(make_init_data(default_fields(auth_date=None)), 401)


def test_non_numeric_auth_date_rejected():
    assert_rejected(make_init_data(default_fields(auth_date="yesterday")), 401)


def test_missing_user_rejected():
    assert_rejected(make_init_data(default_fields(user=None)), 401)


@pytest.mark.parametrize("user", ["{}", json.dumps({"first_name": "x"}), json.dumps({"id": "42"}), "[]", "not-json"])
def test_user_without_valid_id_rejected(user):
    assert_rejected(make_init_data(default_fields(user=user)), 401)
