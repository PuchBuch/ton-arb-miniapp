import logging
from pathlib import Path

import pytest

from app.config import resolve_log_level, settings, setup_logging

APP_DIR = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture
def restore_root_logger():
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield root
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.mark.parametrize("name, expected", [
    ("INFO", logging.INFO), ("debug", logging.DEBUG), (" Warning ", logging.WARNING),
    ("ERROR", logging.ERROR), ("CRITICAL", logging.CRITICAL), ("verbose", None), ("", None),
])
def test_resolve_log_level(name, expected):
    assert resolve_log_level(name) == expected


def test_default_level_is_info():
    assert settings.LOG_LEVEL == "INFO"


def test_setup_uses_given_level(restore_root_logger):
    setup_logging("DEBUG")
    assert restore_root_logger.level == logging.DEBUG


def test_unknown_level_falls_back_to_info(restore_root_logger, caplog):
    setup_logging("LOUD")
    assert restore_root_logger.level == logging.INFO


def test_level_from_env(monkeypatch, restore_root_logger):
    monkeypatch.setattr(settings, "LOG_LEVEL", "WARNING")
    setup_logging()
    assert restore_root_logger.level == logging.WARNING


def test_no_print_in_app_code():
    offenders = [
        f"{path.relative_to(APP_DIR.parent)}:{n}"
        for path in APP_DIR.rglob("*.py")
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "print(" in line and not line.lstrip().startswith("#")
    ]
    assert offenders == []
