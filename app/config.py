from pathlib import Path
from secrets import token_urlsafe

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./data/duoqueue.db"
    analytics_database_url: str = ""
    jwt_secret: SecretStr = Field(default_factory=lambda: SecretStr(token_urlsafe(48)))
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_timeout: float = Field(default=8, gt=0, le=8)
    prompt_file: Path = Path(__file__).with_name("prompts.json")
    heartbeat_seconds: float = Field(default=15, gt=0)
    stream_timeout: float = Field(default=45, gt=0, le=45)
    analytics_limit: int = Field(default=10, gt=0)
