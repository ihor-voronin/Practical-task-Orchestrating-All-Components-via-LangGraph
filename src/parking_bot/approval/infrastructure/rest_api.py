"""REST API for the administrator."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Response
from fastapi import status as http

from parking_bot.approval.application.ports import RequestNotFoundError
from parking_bot.approval.domain import AlreadyDecidedError, ApprovalRequest, RequestStatus
from parking_bot.approval.infrastructure.schemas import (
    ClarifyIn,
    DecisionIn,
    NewRequestIn,
    ReplyIn,
    RequestOut,
)
from parking_bot.approval.infrastructure.sqlite_store import SqliteRequestRepository

RequestId = Annotated[int, Path(gt=0, lt=2**63)]


def create_app(
    repository: SqliteRequestRepository,
    api_key: str,
    clock: Callable[[], datetime] = datetime.now,
) -> FastAPI:
    if not api_key:
        raise RuntimeError("The admin API needs a key. Set PARKING_ADMIN_API_KEY.")

    def authorised(x_api_key: Annotated[str | None, Header()] = None) -> None:
        if x_api_key is None or not hmac.compare_digest(x_api_key.encode(), api_key.encode()):
            raise HTTPException(http.HTTP_401_UNAUTHORIZED, "Missing or wrong API key")

    app = FastAPI(title="CityPark Central admin API")
    protected = [Depends(authorised)]

    def change(request_id: int, action: Callable[[ApprovalRequest], None]) -> RequestOut:
        try:
            return RequestOut.from_domain(repository.update(request_id, action))
        except RequestNotFoundError:
            raise HTTPException(http.HTTP_404_NOT_FOUND, "No such request") from None
        except AlreadyDecidedError:
            raise HTTPException(
                http.HTTP_409_CONFLICT, "The request already has a final decision"
            ) from None

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/requests", dependencies=protected, status_code=http.HTTP_201_CREATED)
    def create_request(new: NewRequestIn, response: Response) -> RequestOut:
        request, created = repository.add(new.reservation_id, new.message, new.details)
        if not created:
            # retry from the bot, same request
            response.status_code = http.HTTP_200_OK
        return RequestOut.from_domain(request)

    @app.get("/requests", dependencies=protected)
    def list_requests(status: RequestStatus | None = None) -> list[RequestOut]:
        return [RequestOut.from_domain(request) for request in repository.list(status)]

    @app.get("/requests/{request_id}", dependencies=protected)
    def get_request(request_id: RequestId) -> RequestOut:
        try:
            return RequestOut.from_domain(repository.get(request_id))
        except RequestNotFoundError:
            raise HTTPException(http.HTTP_404_NOT_FOUND, "No such request") from None

    @app.post("/requests/{request_id}/reply", dependencies=protected)
    def reply(request_id: RequestId, body: ReplyIn) -> RequestOut:
        """Answer in your own words, the agent works out the decision."""
        return change(request_id, lambda request: request.reply(body.message))

    @app.post("/requests/{request_id}/decision", dependencies=protected)
    def decide(request_id: RequestId, body: DecisionIn) -> RequestOut:
        return change(
            request_id,
            lambda request: request.decide(
                body.decision, body.comment, body.decided_by, clock().replace(microsecond=0)
            ),
        )

    @app.post("/requests/{request_id}/clarify", dependencies=protected)
    def clarify(request_id: RequestId, body: ClarifyIn) -> RequestOut:
        """Used by the agent when it cannot tell what the reply means."""
        return change(
            request_id, lambda request: request.ask_clarification(body.message, body.about)
        )

    return app
