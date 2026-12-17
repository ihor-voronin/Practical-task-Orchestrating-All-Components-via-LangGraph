"""Settings (env vars / .env)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Any field can be set with PARKING_<NAME>; the OpenAI key is read from OPENAI_API_KEY."""

    model_config = SettingsConfigDict(
        env_prefix="PARKING_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENAI_API_KEY", "PARKING_OPENAI_API_KEY"),
    )
    chat_model: str = "gpt-4o-mini"
    temperature: float = 0.0
    # a call to the model usually takes 1-4 s; one that hangs is cut here and repeated
    model_timeout: float = 12.0

    embedding_provider: Literal["openai", "fastembed", "fake"] = "openai"
    embedding_model: str = "text-embedding-3-small"

    vector_backend: Literal["milvus", "memory"] = "milvus"
    milvus_uri: str = "http://localhost:19530"
    milvus_collection: str = "parking_knowledge"

    sqlite_path: Path = Path("var/parking.db")
    data_dir: Path = PROJECT_ROOT / "data"

    chunk_size: int = 300
    chunk_overlap: int = 60
    top_k: int = 4

    # "off" keeps reservations pending without asking anyone
    admin_channel: Literal["rest", "off"] = "rest"
    admin_api_url: str = "http://localhost:8000"
    admin_api_key: str = ""
    admin_db_path: Path = Path("var/admin.db")

    # "off" keeps confirmed reservations in the database only
    records_channel: Literal["mcp", "off"] = "mcp"
    records_mcp_url: str = "http://localhost:8001/mcp"
    records_api_key: str = ""
    records_file: Path = Path("var/confirmed_reservations.txt")
    # Host headers the records server answers to, comma separated
    records_allowed_hosts: str = "localhost:*,127.0.0.1:*"

    timezone: str = "Europe/Kyiv"
    max_reservation_days: int = 30

    @property
    def records_hosts(self) -> list[str]:
        return [host.strip() for host in self.records_allowed_hosts.split(",") if host.strip()]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def public_docs_dir(self) -> Path:
        return self.data_dir / "static"

    @property
    def private_docs_dir(self) -> Path:
        return self.data_dir / "private"

    @property
    def eval_dir(self) -> Path:
        return self.data_dir / "eval"


@lru_cache
def get_settings() -> Settings:
    return Settings()
