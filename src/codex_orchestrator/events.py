"""The event bus: one publish path for the store, subscribers, and the dashboard.

Events are durable (SQLite) so the dashboard and ``events tail`` survive a
restart, and fan-out is synchronous so a slow subscriber cannot reorder the
log; each subscriber is isolated from the others.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .models import EventLevel
from .timeutil import to_iso, utcnow


class EventSink(Protocol):
    def append_event(self, **kwargs: Any) -> Any: ...


Subscriber = Callable[["Event"], None]


@dataclass(frozen=True)
class Event:
    type: str
    entity: str
    entity_id: str | None
    level: str
    payload: dict[str, Any]
    ts: str
    id: int | None = None


class EventBus:
    """Publish events to durable storage and in-process subscribers."""

    def __init__(self, sink: EventSink | None = None) -> None:
        self._sink = sink
        self._subscribers: list[Subscriber] = []
        self._lock = threading.Lock()

    def subscribe(self, callback: Subscriber) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: Subscriber) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def publish(
        self,
        type: str,
        entity: str,
        *,
        entity_id: str | None = None,
        level: str = EventLevel.INFO.value,
        payload: Mapping[str, Any] | None = None,
    ) -> Event:
        event = Event(
            type=type,
            entity=entity,
            entity_id=entity_id,
            level=level,
            payload=dict(payload or {}),
            ts=to_iso(utcnow()),
        )
        if self._sink is not None:
            record = self._sink.append_event(
                type=type,
                entity=entity,
                entity_id=entity_id,
                level=level,
                payload=payload,
            )
            event = Event(**{**event.__dict__, "id": record.id})
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(event)
            except Exception:  # a broken plugin must never break the pipeline
                continue
        return event

    # Convenience wrappers keep call sites readable.
    def info(self, type: str, entity: str, **kwargs: Any) -> Event:
        return self.publish(type, entity, level=EventLevel.INFO.value, **kwargs)

    def warning(self, type: str, entity: str, **kwargs: Any) -> Event:
        return self.publish(type, entity, level=EventLevel.WARNING.value, **kwargs)

    def error(self, type: str, entity: str, **kwargs: Any) -> Event:
        return self.publish(type, entity, level=EventLevel.ERROR.value, **kwargs)