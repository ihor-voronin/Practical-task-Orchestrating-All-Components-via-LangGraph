"""MCP server that writes confirmed reservations to the file."""

from __future__ import annotations

import contextlib
import hmac
import logging
import time
from collections import deque
from datetime import datetime

from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from parking_bot.records.domain import RecordError, ReservationRecord
from parking_bot.records.file_store import ReservationFile

logger = logging.getLogger(__name__)

TOOL_NAME = "record_reservation"
MCP_PATH = "/mcp"
MIN_KEY_LENGTH = 16
# a record is a few hundred bytes
MAX_BODY = 16 * 1024
# wrong keys from one address before it only gets 429 (and stops filling the log)
MAX_FAILURES = 10
FAILURE_WINDOW = 60.0


def build_server(store: ReservationFile) -> MCPServer:
    server = MCPServer(
        "parking-records",
        instructions="Stores confirmed parking reservations in a text file.",
        log_level="WARNING",
    )

    @server.tool(name=TOOL_NAME)
    def record_reservation(
        name: str,
        car_number: str,
        period_start: datetime,
        period_end: datetime,
        approved_at: datetime,
    ) -> str:
        """Write a confirmed reservation to the file.

        Calling it again with the same values does not add a second line.
        """
        try:
            record = ReservationRecord(name, car_number, period_start, period_end, approved_at)
        except RecordError as error:
            raise ToolError(str(error)) from error
        try:
            added = store.append(record)
        except OSError as error:
            logger.error("Cannot write the reservations file: %s", error)
            raise ToolError("The reservations file cannot be written") from error
        return "recorded" if added else "already recorded"

    return server


class _BearerKey:
    """Lets a request through to the MCP endpoint only with the right key."""

    def __init__(self, app: ASGIApp, api_key: str, clock=time.monotonic) -> None:
        self._app = app
        self._expected = f"Bearer {api_key}".encode()
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}

    def _recent_failures(self, client: str) -> deque[float]:
        now = self._clock()
        # forget addresses that stopped trying, so the table does not grow for ever
        self._failures = {
            address: failures
            for address, failures in self._failures.items()
            if now - failures[-1] <= FAILURE_WINDOW
        }
        failures = self._failures.setdefault(client, deque())
        while failures and now - failures[0] > FAILURE_WINDOW:
            failures.popleft()
        return failures

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(MCP_PATH):
            await self._app(scope, receive, send)
            return
        if scope["method"] != "POST":
            # a GET would open an event stream that this server never uses
            response = JSONResponse(
                {"detail": "Use POST"}, status_code=405, headers={"Allow": "POST"}
            )
            await response(scope, receive, send)
            return
        given = dict(scope["headers"]).get(b"authorization", b"")
        if hmac.compare_digest(given, self._expected):
            # right key first, the wrong-key count never blocks it
            await self._app(scope, receive, send)
            return
        client = (scope.get("client") or ("unknown",))[0]
        failures = self._recent_failures(client)
        if len(failures) >= MAX_FAILURES:
            response = JSONResponse(
                {"detail": "Too many wrong keys, try again later"},
                status_code=429,
                headers={"Retry-After": str(int(FAILURE_WINDOW))},
            )
        else:
            failures.append(self._clock())
            logger.warning("Wrong or missing key from %s", client)
            response = JSONResponse(
                {"detail": "Missing or wrong API key"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        await response(scope, receive, send)


def create_app(
    store: ReservationFile, api_key: str, allowed_hosts: list[str] | None = None
) -> FastAPI:
    if len(api_key) < MIN_KEY_LENGTH:
        raise RuntimeError(
            f"The records server needs a key of at least {MIN_KEY_LENGTH} characters. "
            "Set PARKING_RECORDS_API_KEY."
        )
    server = build_server(store)
    # the SDK checks the Host header, so a web page cannot reach the server
    # through a DNS name that points at localhost
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts or ["localhost:*", "127.0.0.1:*"],
    )
    mcp_app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_BODY,
        transport_security=security,
    )

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async with server.session_manager.run():
            yield

    app = FastAPI(
        title="CityPark Central records",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.mount("/", mcp_app)
    app.add_middleware(_BearerKey, api_key=api_key)
    return app
