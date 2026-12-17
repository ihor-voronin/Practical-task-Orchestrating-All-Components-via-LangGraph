"""Client side: sends a record to the MCP server."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from parking_bot.records.domain import RecordError, RecordsUnavailableError, ReservationRecord
from parking_bot.records.mcp_server import TOOL_NAME


class McpRecordsClient:
    """Calls the record_reservation tool of the records server."""

    def __init__(self, url: str, api_key: str, *, server: Any = None, timeout: float = 5.0):
        self._url = url
        self._api_key = api_key
        # tests pass the server object and skip HTTP
        self._server = server
        self._timeout = timeout

    async def _call(self, arguments: dict[str, str]) -> str:
        if self._server is not None:
            return await self._call_tool(self._server, arguments)
        statuses: list[int] = []

        async def remember(response) -> None:
            statuses.append(response.status_code)

        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with create_mcp_http_client(headers=headers) as http:
            http.event_hooks["response"].append(remember)
            try:
                return await self._call_tool(
                    streamable_http_client(self._url, http_client=http), arguments
                )
            except RecordError:
                raise
            except Exception as error:
                if 401 in statuses or 429 in statuses:
                    raise RecordsUnavailableError(
                        "The records server did not accept the key"
                    ) from error
                raise

    async def _call_tool(self, target: Any, arguments: dict[str, str]) -> str:
        async with Client(target, read_timeout_seconds=self._timeout) as client:
            result = await client.call_tool(TOOL_NAME, arguments)
        text = " ".join(getattr(block, "text", "") for block in result.content).strip()
        if result.is_error:
            raise RecordError(text or "The records server refused the record")
        return text

    def record(self, record: ReservationRecord) -> bool:
        """Returns True if a line was added, False if it was there already."""
        arguments = {
            "name": record.name,
            "car_number": record.car_number,
            "period_start": record.start_at.isoformat(),
            "period_end": record.end_at.isoformat(),
            "approved_at": record.approved_at.isoformat(),
        }
        try:
            # the SDK waits much longer than its own timeout when the server hangs
            answer = asyncio.run(asyncio.wait_for(self._call(arguments), self._timeout))
        except RecordError:
            raise
        except Exception as error:
            raise RecordsUnavailableError(
                f"Cannot reach the records server at {self._url}. "
                "Is 'parking-bot records-server' running?"
            ) from error
        return answer == "recorded"
