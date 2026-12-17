"""Interfaces the agent depends on."""

from __future__ import annotations

from typing import Protocol

from parking_bot.approval.domain import ApprovalRequest, Decision
from parking_bot.records import ReservationRecord


class ChannelError(Exception):
    """Admin service unreachable or returned an error."""


class RequestNotFoundError(Exception):
    pass


class RequestGoneError(ChannelError):
    """The admin service does not know the request (its database was reset)."""


class AdminChannel(Protocol):
    def send(
        self, reservation_id: int, message: str, details: dict[str, str]
    ) -> ApprovalRequest: ...

    def fetch(self, request_id: int) -> ApprovalRequest: ...

    def resolve(self, request_id: int, decision: Decision, comment: str) -> ApprovalRequest: ...

    def ask_clarification(self, request_id: int, message: str, about: str) -> ApprovalRequest: ...


class ReservationRecords(Protocol):
    """Where confirmed reservations are written (the MCP records server)."""

    def record(self, record: ReservationRecord) -> bool: ...
