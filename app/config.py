import logging

from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    BOT_TOKEN: str
    BOT_USERNAME: str = ""
    WEBAPP_URL: str
    DB_PATH: str = "alerts.db"
    # Необязательный ключ toncenter.com: без него ~1 запрос/с при обновлении резервов DeDust
    TONCENTER_API_KEY: str = ""
    # Необязательный ключ swap.coffee для агрегации котировок по всем TON DEX
    SWAP_COFFEE_API_KEY: str = ""
    # Необязательные read-only API-ключи бирж для проверки статуса ввода/вывода и точных комиссий
    BYBIT_API_KEY: str = ""
    BYBIT_API_SECRET: str = ""
    OKX_API_KEY: str = ""
    OKX_API_SECRET: str = ""
    OKX_PASSPHRASE: str = ""
    # DEBUG / INFO / WARNING / ERROR / CRITICAL
    LOG_LEVEL: str = "INFO"

settings = Settings()

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

def resolve_log_level(name: str) -> int | None:
    """Имя уровня → число; None, если имя неизвестно."""
    level = logging.getLevelName(str(name).strip().upper())
    return level if isinstance(level, int) else None

def setup_logging(level_name: str | None = None) -> None:
    """Настраивает корневой логгер; уровень — из LOG_LEVEL (по умолчанию INFO)."""
    name = settings.LOG_LEVEL if level_name is None else level_name
    level = resolve_log_level(name)
    logging.basicConfig(level=level or logging.INFO, format=LOG_FORMAT, force=True)
    if level is None:
        logging.getLogger(__name__).warning("Неизвестный LOG_LEVEL=%r, используется INFO", name)
