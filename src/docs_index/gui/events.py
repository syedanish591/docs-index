"""Server-sent events: a small thread-safe bus from the sync threads to every open page.

Sync worker threads call ``publish``; each open page holds one ``Subscription`` whose queue lives
on the server's event loop. A page that cannot keep up loses its oldest events and is told to
reload the folder list (``resync``), so a slow tab never slows indexing or grows memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass

QUEUE_SIZE = 256
HEARTBEAT_SECONDS = 15.0


@dataclass(frozen=True)
class Event:
    kind: str
    data: dict[str, object]

    def encode(self) -> bytes:
        return (
            f"event: {self.kind}\ndata: {json.dumps(self.data, separators=(',', ':'))}\n\n".encode()
        )


class Subscription:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.queue: asyncio.Queue[Event] = asyncio.Queue(QUEUE_SIZE)

    def push(self, event: Event) -> None:
        """Runs on the loop thread."""
        while True:
            try:
                self.queue.put_nowait(event)
                return
            except asyncio.QueueFull:
                self.queue.get_nowait()  # drop the oldest and say so
                event = Event("resync", {})

    def deliver(self, event: Event) -> None:
        with contextlib.suppress(RuntimeError):  # the loop is closed: the page is gone
            self._loop.call_soon_threadsafe(self.push, event)


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[Subscription] = set()

    def publish(self, kind: str, **data: object) -> None:
        event = Event(kind, data)
        with self._lock:
            targets = list(self._subscribers)
        for subscription in targets:
            subscription.deliver(event)

    def subscribe(self) -> Subscription:
        subscription = Subscription(asyncio.get_running_loop())
        with self._lock:
            self._subscribers.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        with self._lock:
            self._subscribers.discard(subscription)

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subscribers)


async def stream(
    bus: EventBus,
    is_disconnected: Callable[[], Awaitable[bool]],
    heartbeat: float = HEARTBEAT_SECONDS,
    poll: float = 1.0,
) -> AsyncGenerator[bytes]:
    """The body of ``GET /api/events``: ``hello`` at once, then events, a ping when quiet.

    The page's disconnect is checked every ``poll`` seconds, so a closed tab frees its queue
    within about a second even when nothing is happening.
    """
    subscription = bus.subscribe()
    quiet = 0.0
    try:
        yield Event("hello", {}).encode()
        while not await is_disconnected():
            try:
                event = await asyncio.wait_for(subscription.queue.get(), poll)
            except TimeoutError:
                quiet += poll
                if quiet >= heartbeat:
                    quiet = 0.0
                    yield b": ping\n\n"
            else:
                quiet = 0.0
                yield event.encode()
    finally:
        bus.unsubscribe(subscription)
