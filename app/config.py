from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    BOT_TOKEN: str
    BOT_USERNAME: str = ""
    WEBAPP_URL: str
    DB_PATH: str = "alerts.db"
    # Необязательный ключ toncenter.com: без него ~1 запрос/с при обновлении резервов DeDust
    TONCENTER_API_KEY: str = ""

    class Config:
        env_file = ".env"

settings = Settings()
