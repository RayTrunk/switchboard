"""SSE Broadcaster: diff-based state pushing and 15-second UTC heartbeats."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from typing import AsyncGenerator

from app.models import WallboardState

logger = logging.getLogger(__name__)


def compute_state_hash(state: WallboardState) -> str:
    """Hash WallboardState excluding volatile timestamp so only real changes push."""
    data = state.model_dump()
    data.pop("updated_at", None)
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def format_sse(event: str, data: str) -> str:
    """Format a single Server-Sent Events frame."""
    return f"event: {event}\ndata: {data}\n\n"


class SSEBroadcaster:
    """Manages per-board SSE client queues, state hashing, and heartbeat frames."""

    def __init__(
        self,
        heartbeat_interval_sec: float = 15.0,
        max_clients_per_board: int = 25,
        max_total_clients: int = 100,
    ) -> None:
        self._heartbeat_interval = heartbeat_interval_sec
        self.max_clients_per_board = max_clients_per_board
        self.max_total_clients = max_total_clients
        self._subscribers: dict[str, set[asyncio.Queue[str | None]]] = {}
        self._latest_payload: dict[str, str] = {}
        self._latest_hash: dict[str, str] = {}

    def can_accept(self, board_slug: str) -> bool:
        """Check whether another SSE client can be accepted within configured bounds."""
        if self.subscriber_count() >= self.max_total_clients:
            return False
        if self.subscriber_count(board_slug) >= self.max_clients_per_board:
            return False
        return True

    def subscriber_count(self, board_slug: str | None = None) -> int:
        if board_slug is not None:
            return len(self._subscribers.get(board_slug, set()))
        return sum(len(qs) for qs in self._subscribers.values())

    def get_latest_payload(self, board_slug: str) -> str | None:
        return self._latest_payload.get(board_slug)

    async def publish(self, state: WallboardState, force: bool = False) -> bool:
        """Broadcast state to all clients of state.board_slug if hash changed."""
        slug = state.board_slug
        new_hash = compute_state_hash(state)
        if not force and self._latest_hash.get(slug) == new_hash:
            return False

        payload_json = state.model_dump_json()
        self._latest_hash[slug] = new_hash
        self._latest_payload[slug] = payload_json

        frame = format_sse("state", payload_json)
        queues = list(self._subscribers.get(slug, set()))
        for queue in queues:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                pass
        return True

    def invalidate_board(self, board_slug: str) -> None:
        """Clear cached hash/payload when a board configuration is modified or deleted."""
        self._latest_hash.pop(board_slug, None)
        self._latest_payload.pop(board_slug, None)

    def disconnect_board(self, board_slug: str) -> None:
        """Force-close all active SSE streams for a board (e.g. token rotated or deleted)."""
        queues = list(self._subscribers.get(board_slug, set()))
        for queue in queues:
            while queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    async def subscribe(
        self,
        board_slug: str,
        initial_state: WallboardState | None = None,
    ) -> AsyncGenerator[str, None]:
        """Yield SSE frames (initial state, live state diffs, and 15s heartbeats)."""
        queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=16)
        self._subscribers.setdefault(board_slug, set()).add(queue)
        logger.debug(
            "SSE client connected to board '%s' (total=%d)",
            board_slug,
            len(self._subscribers[board_slug]),
        )

        try:
            # Immediately send latest known state so the screen renders without delay
            if initial_state is not None:
                yield format_sse("state", initial_state.model_dump_json())
            elif board_slug in self._latest_payload:
                yield format_sse("state", self._latest_payload[board_slug])

            # Also send an initial heartbeat right away
            yield self._make_heartbeat_frame()
            next_heartbeat = time.monotonic() + self._heartbeat_interval

            while True:
                remaining = max(0.05, next_heartbeat - time.monotonic())
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=remaining)
                    if frame is None:
                        break
                    yield frame
                    if time.monotonic() >= next_heartbeat:
                        yield self._make_heartbeat_frame()
                        next_heartbeat = time.monotonic() + self._heartbeat_interval
                except asyncio.TimeoutError:
                    yield self._make_heartbeat_frame()
                    next_heartbeat = time.monotonic() + self._heartbeat_interval
        except asyncio.CancelledError:
            raise
        finally:
            subs = self._subscribers.get(board_slug)
            if subs is not None:
                subs.discard(queue)
                if not subs:
                    self._subscribers.pop(board_slug, None)
            logger.debug("SSE client disconnected from board '%s'", board_slug)

    @staticmethod
    def _make_heartbeat_frame() -> str:
        ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        return format_sse("heartbeat", json.dumps({"timestamp": ts}))
