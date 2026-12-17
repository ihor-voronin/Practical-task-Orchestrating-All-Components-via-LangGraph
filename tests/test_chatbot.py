from datetime import datetime

import pytest

from parking_bot.approval import AdminAgent
from parking_bot.chatbot import (
    ChatBot,
    build_admin_agent,
    build_chatbot,
    build_dependencies,
    build_recorder,
    build_sync,
    make_clock,
)
from parking_bot.config import Settings
from parking_bot.graph import build_graph
from parking_bot.graph.nodes import TECHNICAL_ERROR


@pytest.fixture
def offline_settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        openai_api_key="test-key",
        sqlite_path=tmp_path / "parking.db",
        vector_backend="memory",
        embedding_provider="fake",
        admin_channel="off",
    )


def test_clock_returns_naive_local_minutes(offline_settings):
    now = make_clock(offline_settings)()

    assert now.tzinfo is None
    assert (now.second, now.microsecond) == (0, 0)
    assert abs(now - datetime.now(offline_settings.tz).replace(tzinfo=None)).total_seconds() < 120


def test_build_dependencies_indexes_the_memory_store_and_creates_the_db(offline_settings):
    deps = build_dependencies(offline_settings)

    assert not deps.knowledge_base.is_empty()
    assert sum(deps.repository.count_spaces().values()) == 60
    assert offline_settings.sqlite_path.exists()
    assert deps.top_k == offline_settings.top_k


def test_build_dependencies_reuses_a_given_knowledge_base(offline_settings, knowledge_base):
    deps = build_dependencies(offline_settings, knowledge_base=knowledge_base)

    assert deps.knowledge_base is knowledge_base


def test_empty_milvus_collection_is_reported_before_the_chat_starts(offline_settings, monkeypatch):
    class EmptyKnowledgeBase:
        def is_empty(self):
            return True

    settings = offline_settings.model_copy(update={"vector_backend": "milvus"})
    monkeypatch.setattr(
        "parking_bot.chatbot.build_knowledge_base", lambda *a, **kw: EmptyKnowledgeBase()
    )

    with pytest.raises(RuntimeError, match="parking-bot ingest"):
        build_dependencies(settings)


def test_build_chatbot_answers_without_a_model_call_when_input_is_blocked(offline_settings):
    bot = build_chatbot(offline_settings)

    turn = bot.ask("What is the barrier override code?")

    assert turn.blocked and not turn.error


def test_a_failing_model_gives_an_apology_instead_of_a_traceback(deps, assistant):
    def broken(*args, **kwargs):
        raise TimeoutError("model did not answer")

    assistant.classify = broken
    bot = ChatBot(build_graph(deps))

    turn = bot.ask("What are the prices?")

    assert turn.error and turn.answer == TECHNICAL_ERROR
    # the conversation is still usable afterwards
    del assistant.classify
    assert not bot.ask("What are the prices?").error


def test_no_administrator_agent_when_the_channel_is_off(offline_settings):
    assert build_dependencies(offline_settings).admin_agent is None


def test_administrator_agent_is_built_for_the_rest_channel(offline_settings, repo, admin_model):
    settings = offline_settings.model_copy(
        update={
            "admin_channel": "rest",
            "admin_api_key": "secret",
            "records_api_key": "records-secret-0123456789",
        }
    )

    agent = build_admin_agent(settings, admin_model, repo, datetime.now)

    assert isinstance(agent, AdminAgent)
    assert build_recorder(settings, repo, datetime.now) is not None


def test_records_server_without_a_key_is_reported(offline_settings, repo, admin_model):
    settings = offline_settings.model_copy(
        update={"admin_channel": "rest", "admin_api_key": "secret", "records_api_key": ""}
    )

    with pytest.raises(RuntimeError, match="PARKING_RECORDS_API_KEY"):
        build_recorder(settings, repo, datetime.now)


def test_records_can_be_switched_off(offline_settings, repo, admin_model):
    settings = offline_settings.model_copy(
        update={"admin_channel": "rest", "admin_api_key": "secret", "records_channel": "off"}
    )

    assert build_recorder(settings, repo, datetime.now) is None


def test_no_recorder_without_the_administrator(offline_settings, repo):
    assert build_recorder(offline_settings, repo, datetime.now) is None


def test_rest_channel_without_a_key_is_reported(offline_settings, repo, admin_model):
    settings = offline_settings.model_copy(update={"admin_channel": "rest", "admin_api_key": ""})

    with pytest.raises(RuntimeError, match="PARKING_ADMIN_API_KEY"):
        build_admin_agent(settings, admin_model, repo, datetime.now)


def test_one_key_for_both_services_is_refused(offline_settings, repo, admin_model):
    key = "one-key-for-everything-0123"
    settings = offline_settings.model_copy(
        update={"admin_channel": "rest", "admin_api_key": key, "records_api_key": key}
    )

    with pytest.raises(RuntimeError, match="must differ"):
        build_recorder(settings, repo, datetime.now)


def test_build_sync_works_without_the_vector_store(offline_settings):
    settings = offline_settings.model_copy(
        update={
            "admin_channel": "rest",
            "admin_api_key": "secret",
            "records_api_key": "records-secret-0123456789",
            "vector_backend": "milvus",
            "milvus_uri": "http://127.0.0.1:1",
        }
    )

    graph, repository = build_sync(settings)

    assert {"administrator_approval", "data_recording"} <= set(graph.get_graph().nodes)
    assert repository.list_pending() == []


def test_build_sync_checks_the_keys(offline_settings):
    settings = offline_settings.model_copy(
        update={"admin_channel": "rest", "admin_api_key": "secret", "records_api_key": ""}
    )

    with pytest.raises(RuntimeError, match="PARKING_RECORDS_API_KEY"):
        build_sync(settings)


def test_failed_build_does_not_keep_the_database_open(offline_settings, monkeypatch, tmp_path):
    import parking_bot.chatbot

    def broken(settings, embeddings):
        raise RuntimeError("collection is empty")

    monkeypatch.setattr(parking_bot.chatbot, "build_knowledge_base", broken)
    settings = offline_settings.model_copy(update={"sqlite_path": tmp_path / "parking.db"})

    with pytest.raises(RuntimeError, match="collection is empty"):
        build_dependencies(settings)

    # on Windows an open connection would not let the file go
    (tmp_path / "parking.db").unlink()


def test_model_calls_are_cut_at_the_configured_timeout(offline_settings):
    from parking_bot.assistant import build_chat_model

    model = build_chat_model(offline_settings.model_copy(update={"model_timeout": 7}))

    assert model.request_timeout == 7
    assert model.max_retries == 2


def test_embedding_calls_have_the_same_timeout(offline_settings):
    from parking_bot.rag.embeddings import build_embeddings

    settings = offline_settings.model_copy(
        update={"embedding_provider": "openai", "model_timeout": 7}
    )

    embeddings = build_embeddings(settings)

    assert embeddings.request_timeout == 7
