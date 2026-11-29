from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    BOT_TOKEN: str
    BOT_USERNAME: str = ""
    WEBAPP_URL: str
    DB_PATH: str = "alerts.db"
    # Необязательный ключ toncenter.com: без него ~1 запрос/с при обновлении резервов DeDust
    TONCENTER_API_KEY: str = ""

settings = Settings()
