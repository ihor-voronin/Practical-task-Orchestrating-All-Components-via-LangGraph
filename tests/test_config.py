from pathlib import Path

from parking_bot.config import Settings


def test_defaults_are_sane(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    settings = Settings(_env_file=None)

    assert settings.vector_backend == "milvus"
    assert settings.top_k > 0
    assert settings.chunk_overlap < settings.chunk_size
    assert settings.openai_api_key is None


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("PARKING_TOP_K", "7")
    monkeypatch.setenv("PARKING_VECTOR_BACKEND", "memory")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    settings = Settings(_env_file=None)

    assert settings.top_k == 7
    assert settings.vector_backend == "memory"
    assert settings.openai_api_key == "test-key"


def test_derived_paths_and_timezone(tmp_path: Path):
    settings = Settings(_env_file=None, data_dir=tmp_path, timezone="Europe/Kyiv")

    assert settings.public_docs_dir == tmp_path / "static"
    assert settings.private_docs_dir == tmp_path / "private"
    assert settings.tz.key == "Europe/Kyiv"


def test_approval_defaults_and_overrides(monkeypatch):
    defaults = Settings(_env_file=None)
    assert (defaults.admin_channel, defaults.admin_api_url) == ("rest", "http://localhost:8000")
    assert defaults.admin_api_key == ""

    monkeypatch.setenv("PARKING_ADMIN_CHANNEL", "off")
    monkeypatch.setenv("PARKING_ADMIN_API_KEY", "secret")
    overridden = Settings(_env_file=None)
    assert (overridden.admin_channel, overridden.admin_api_key) == ("off", "secret")


def test_records_defaults_and_overrides(monkeypatch):
    defaults = Settings(_env_file=None)
    assert (defaults.records_channel, defaults.records_mcp_url) == (
        "mcp",
        "http://localhost:8001/mcp",
    )
    assert defaults.records_file.name == "confirmed_reservations.txt"

    monkeypatch.setenv("PARKING_RECORDS_CHANNEL", "off")
    monkeypatch.setenv("PARKING_RECORDS_FILE", "elsewhere/list.txt")
    overridden = Settings(_env_file=None)
    assert (overridden.records_channel, overridden.records_file.name) == ("off", "list.txt")


def test_allowed_hosts_are_split_on_commas():
    settings = Settings(_env_file=None, records_allowed_hosts="records:8001, localhost:*,")

    assert settings.records_hosts == ["records:8001", "localhost:*"]
