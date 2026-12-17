import pytest

from conftest import ADMIN_KEY
from parking_bot.approval.infrastructure import create_app

AUTH = {"X-API-Key": ADMIN_KEY}
NEW = {"reservation_id": 7, "message": "Please review", "details": {"car_number": "AA1234BB"}}


@pytest.fixture
def request_id(admin_client) -> int:
    return admin_client.post("/requests", json=NEW, headers=AUTH).json()["id"]


def test_health_needs_no_key(admin_client):
    assert admin_client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
def test_requests_are_refused_without_the_right_key(admin_client, headers):
    assert admin_client.get("/requests", headers=headers).status_code == 401
    assert admin_client.post("/requests", json=NEW, headers=headers).status_code == 401


def test_service_does_not_start_without_a_key(admin_repo):
    with pytest.raises(RuntimeError):
        create_app(admin_repo, "")


def test_create_then_list_pending(admin_client):
    created = admin_client.post("/requests", json=NEW, headers=AUTH)

    assert created.status_code == 201
    listed = admin_client.get("/requests", params={"status": "pending"}, headers=AUTH).json()
    assert [item["reservation_id"] for item in listed] == [7]


def test_repeated_create_returns_the_same_request(admin_client, request_id):
    again = admin_client.post("/requests", json=NEW, headers=AUTH)

    assert again.status_code == 200
    assert again.json()["id"] == request_id


def test_invalid_body_is_rejected(admin_client):
    response = admin_client.post("/requests", json={"reservation_id": 7}, headers=AUTH)

    assert response.status_code == 422


def test_unknown_request_is_404(admin_client):
    assert admin_client.get("/requests/99", headers=AUTH).status_code == 404
    reply = admin_client.post("/requests/99/reply", json={"message": "ok"}, headers=AUTH)
    assert reply.status_code == 404


def test_free_text_reply_waits_for_the_agent(admin_client, request_id):
    response = admin_client.post(
        f"/requests/{request_id}/reply", json={"message": "Fine, let them in"}, headers=AUTH
    )

    assert response.json()["status"] == "replied"
    assert response.json()["admin_reply"] == "Fine, let them in"


def test_decision_is_stored_and_cannot_be_changed(admin_client, request_id):
    decided = admin_client.post(
        f"/requests/{request_id}/decision",
        json={"decision": "refused", "comment": "Level closed"},
        headers=AUTH,
    )
    second = admin_client.post(
        f"/requests/{request_id}/decision", json={"decision": "approved"}, headers=AUTH
    )

    assert decided.json()["status"] == "refused"
    assert decided.json()["decided_by"] == "administrator"
    assert second.status_code == 409
    assert admin_client.get(f"/requests/{request_id}", headers=AUTH).json()["status"] == "refused"


def test_clarification_returns_the_request_to_the_queue(admin_client, request_id):
    admin_client.post(f"/requests/{request_id}/reply", json={"message": "hm"}, headers=AUTH)

    response = admin_client.post(
        f"/requests/{request_id}/clarify", json={"message": "Approve or refuse?"}, headers=AUTH
    )

    assert response.json()["status"] == "pending"
    assert response.json()["agent_note"] == "Approve or refuse?"


def test_blank_reply_is_refused(admin_client, request_id):
    response = admin_client.post(
        f"/requests/{request_id}/reply", json={"message": "   "}, headers=AUTH
    )

    assert response.status_code == 422


def test_huge_ids_are_refused_not_crashed(admin_client):
    huge = 2**64
    created = admin_client.post(
        "/requests", json={"reservation_id": huge, "message": "m"}, headers=AUTH
    )

    assert created.status_code == 422
    assert admin_client.get(f"/requests/{huge}", headers=AUTH).status_code == 422


def test_decision_time_comes_from_the_clock_the_service_was_given(admin_repo):
    from datetime import datetime

    from fastapi.testclient import TestClient

    client = TestClient(create_app(admin_repo, ADMIN_KEY, lambda: datetime(2030, 5, 1, 14, 42, 7)))
    created = client.post("/requests", json=NEW, headers=AUTH).json()["id"]

    decided = client.post(
        f"/requests/{created}/decision", json={"decision": "approved"}, headers=AUTH
    ).json()

    assert decided["decided_at"] == "2030-05-01T14:42:07"
