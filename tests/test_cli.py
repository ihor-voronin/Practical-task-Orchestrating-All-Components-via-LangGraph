import pytest

from parking_bot import cli
from parking_bot.config import Settings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        sqlite_path=tmp_path / "parking.db",
        vector_backend="memory",
        embedding_provider="fake",
        admin_api_key="test-key",
        admin_db_path=tmp_path / "admin.db",
        records_api_key="records-test-key-0123456789",
        records_file=tmp_path / "confirmed.txt",
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    return settings


def test_parser_requires_a_known_command():
    parser = cli.build_parser()

    assert parser.parse_args(["chat", "-v"]).verbose is True
    with pytest.raises(SystemExit):
        parser.parse_args(["unknown"])


def test_init_db_creates_database(settings, capsys):
    assert cli.main(["init-db"]) == 0

    assert settings.sqlite_path.exists()
    assert "60 parking spaces" in capsys.readouterr().out


def test_ingest_reports_chunk_count(settings, capsys):
    assert cli.main(["ingest"]) == 0

    assert "chunks into the memory vector store" in capsys.readouterr().out


def test_missing_api_key_is_reported_not_raised(settings, capsys, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    assert cli.main(["chat"]) == 1
    assert "OPENAI_API_KEY" in capsys.readouterr().err


@pytest.fixture
def admin_service(settings, admin_client, monkeypatch):
    """Point the administrator's commands at the in-process API."""
    from parking_bot.approval.infrastructure import RestAdminChannel

    channel = RestAdminChannel("http://testserver", "test-key", client=admin_client)
    monkeypatch.setattr(cli, "_admin_channel", lambda settings: channel)
    return channel


def test_admin_list_is_empty_at_first(admin_service, capsys):
    assert cli.main(["admin", "list"]) == 0

    assert "No pending requests." in capsys.readouterr().out


def test_admin_approves_a_request_from_the_command_line(admin_service, capsys):
    request = admin_service.send(7, "Please review reservation 7", {})

    assert cli.main(["admin", "list"]) == 0
    assert "Please review reservation 7" in capsys.readouterr().out
    assert cli.main(["admin", "approve", str(request.id), "-c", "Welcome"]) == 0

    assert "[approved]" in capsys.readouterr().out
    assert admin_service.fetch(request.id).comment == "Welcome"
    assert cli.main(["admin", "list"]) == 0
    assert "No pending requests." in capsys.readouterr().out


def test_admin_refuses_and_replies(admin_service, capsys):
    first = admin_service.send(7, "one", {})
    second = admin_service.send(8, "two", {})

    assert cli.main(["admin", "refuse", str(first.id)]) == 0
    assert cli.main(["admin", "reply", str(second.id), "ok, let them park"]) == 0

    assert admin_service.fetch(first.id).status == "refused"
    assert admin_service.fetch(second.id).admin_reply == "ok, let them park"
    assert cli.main(["admin", "list", "--all"]) == 0
    assert "[refused]" in capsys.readouterr().out


def test_admin_error_is_reported_not_raised(admin_service, capsys):
    assert cli.main(["admin", "approve", "99"]) == 1

    assert "404" in capsys.readouterr().err


def test_admin_commands_need_the_key(settings, capsys, monkeypatch):
    monkeypatch.setattr(
        cli, "get_settings", lambda: settings.model_copy(update={"admin_api_key": ""})
    )

    assert cli.main(["admin", "list"]) == 1
    assert "PARKING_ADMIN_API_KEY" in capsys.readouterr().err


def test_admin_api_command_starts_the_service(settings, monkeypatch):
    started = {}

    def fake_run(app, host, port, log_level):
        started.update(app=app, host=host, port=port)

    monkeypatch.setattr("uvicorn.run", fake_run)

    assert cli.main(["admin-api", "--port", "8123"]) == 0

    assert (started["host"], started["port"]) == ("127.0.0.1", 8123)
    assert started["app"].title.startswith("CityPark Central")
    assert settings.admin_db_path.exists()


def test_sync_approvals_needs_the_admin_channel(settings, capsys, monkeypatch):
    monkeypatch.setattr(
        cli, "get_settings", lambda: settings.model_copy(update={"admin_channel": "off"})
    )

    assert cli.main(["sync-approvals"]) == 1
    assert "nothing to sync" in capsys.readouterr().err


def test_sync_approvals_prints_what_changed(
    admin_agent, admin_service, reservation, monkeypatch, capsys
):
    from langchain_core.messages import AIMessage

    import parking_bot.assistant
    import parking_bot.chatbot

    admin_agent._writer.steps[1].responses = [AIMessage("Please approve.")]
    admin_service.decide(admin_agent.submit(reservation), "approved", "Welcome")
    monkeypatch.setattr(parking_bot.assistant, "build_chat_model", lambda settings: None)
    monkeypatch.setattr(parking_bot.chatbot, "build_admin_agent", lambda *args: admin_agent)

    assert cli.main(["sync-approvals"]) == 0
    assert "confirmed (Welcome), written to the file" in capsys.readouterr().out


def test_records_server_command_starts_the_mcp_server(settings, monkeypatch):
    started = {}

    def fake_run(app, host, port, log_level, proxy_headers):
        started.update(app=app, host=host, port=port)

    monkeypatch.setattr("uvicorn.run", fake_run)

    assert cli.main(["records-server", "--port", "8124"]) == 0

    assert (started["host"], started["port"]) == ("127.0.0.1", 8124)
    assert any(route.path == "/health" for route in started["app"].routes)


def test_records_server_command_needs_a_key(settings, capsys, monkeypatch):
    monkeypatch.setattr(
        cli, "get_settings", lambda: settings.model_copy(update={"records_api_key": ""})
    )

    assert cli.main(["records-server"]) == 1
    assert "PARKING_RECORDS_API_KEY" in capsys.readouterr().err


def test_records_server_does_not_start_without_a_writable_file(settings, capsys, monkeypatch):
    unusable = settings.model_copy(update={"records_file": settings.sqlite_path.parent})
    monkeypatch.setattr(cli, "get_settings", lambda: unusable)

    assert cli.main(["records-server"]) == 1
    assert "Cannot write" in capsys.readouterr().err


def test_sync_approvals_exits_1_while_a_write_is_missing(
    admin_agent, admin_service, records, reservation, monkeypatch, capsys
):
    from langchain_core.messages import AIMessage

    import parking_bot.assistant
    import parking_bot.chatbot

    admin_agent._writer.steps[1].responses = [AIMessage("Please approve.")]
    admin_service.decide(admin_agent.submit(reservation), "approved", "")
    records.down = True
    monkeypatch.setattr(parking_bot.assistant, "build_chat_model", lambda settings: None)
    monkeypatch.setattr(parking_bot.chatbot, "build_admin_agent", lambda *args: admin_agent)

    assert cli.main(["sync-approvals"]) == 1
    assert "not in the file yet" in capsys.readouterr().out
