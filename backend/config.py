"""App settings, loaded from the .env file in the project root."""

from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    openrouter_api_key: str = ""
    model: str = "deepseek/deepseek-v4.1-flash"
    # Cap on tokens per LLM reply (includes the model's hidden reasoning). Without it,
    # OpenRouter reserves credits for the model's maximum output (e.g. 131k tokens).
    max_tokens: int = 4096
    timezone: str = "Asia/Kolkata"

    google_credentials_file: str = "credentials.json"
    google_token_file: str = "token.json"

    api_url: str = "http://localhost:8000"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def credentials_path(self) -> Path:
        return ROOT / self.google_credentials_file

    @property
    def token_path(self) -> Path:
        return ROOT / self.google_token_file


settings = Settings()
