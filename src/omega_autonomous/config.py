from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "OMEGA AUTONOMOUS"
    app_env: str = "development"
    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://omega:change-me@localhost:5432/omega"
    api_key: SecretStr | None = None
    spending_enabled: bool = False

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
