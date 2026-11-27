from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    BOT_TOKEN: str
    BOT_USERNAME: str = ""
    WEBAPP_URL: str
    DB_PATH: str = "alerts.db"

    class Config:
        env_file = ".env"

settings = Settings()
