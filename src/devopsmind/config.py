from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    PROJECT_NAME: str = "DevOpsMind AI"
    BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent
    DATA_DIR: Path = BASE_DIR / "data"
    DB_PATH: Path = DATA_DIR / "devopsmind.db"

    # Ollama Settings
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen2.5-coder:14b"
    OLLAMA_EMBEDDING_MODEL: str = "nomic-embed-text"
    LOGIN_HEALTH_CACHE_TTL_SECONDS: int = Field(default=30, ge=5, le=300)
    LOGIN_HEALTH_TIMEOUT_SECONDS: float = Field(default=1.5, ge=0.1, le=3.0)
    TEST_SANDBOX_IMAGE: str = ""

    @field_validator("OLLAMA_BASE_URL")
    @classmethod
    def require_local_ollama(cls, value: str) -> str:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").casefold()
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.password is not None
            or hostname not in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("OLLAMA_BASE_URL must point to a local Ollama instance")
        return value


settings = Settings()
