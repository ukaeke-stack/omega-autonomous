"""Leased transactional-outbox delivery to an explicitly configured publisher.

Delivery is at-least-once. Publishers must deduplicate using the stable event_key
because a successful publish followed by a lost acknowledgement can cause redelivery.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from threading import Event, Lock
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from omega_autonomous.outbox import (
    OutboxError,
    claim_outbox_events,
    fail_outbox_event,
    mark_outbox_published,
)

logger = logging.getLogger("omega_autonomous.dispatcher")


@dataclass(frozen=True)
class OutboxMessage:
    """Immutable snapshot passed to a publisher outside the database transaction."""

    id: UUID
    event_key: str
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: dict


class EventPublisher(Protocol):
    """Transport adapter contract. Implementations must deduplicate event_key."""

    def publish(self, message: OutboxMessage) -> None: ...


class OutboxDispatcher:
    """Claim, publish and acknowledge outbox messages with bounded retries."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        dispatcher_id: str,
        publisher: EventPublisher,
        batch_size: int = 20,
        poll_interval_seconds: float = 1.0,
        lease_seconds: int = 60,
        base_backoff_seconds: int = 5,
        max_backoff_seconds: int = 300,
    ) -> None:
        if not dispatcher_id or len(dispatcher_id) > 200 or dispatcher_id.strip() != dispatcher_id:
            raise ValueError("dispatcher_id must contain 1-200 non-whitespace-padded characters")
        if not 1 <= batch_size <= 100:
            raise ValueError("batch_size must be between 1 and 100")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if base_backoff_seconds < 1 or max_backoff_seconds < base_backoff_seconds:
            raise ValueError("backoff limits must be positive and maximum must be >= base")

        self.session_factory = session_factory
        self.dispatcher_id = dispatcher_id
        # A fresh owner token prevents a restarted process reusing an old lease identity.
        self.lease_owner = f"{dispatcher_id[:150]}:{uuid4().hex}"
        self._run_lock = Lock()
        self.publisher = publisher
        self.batch_size = batch_size
        self.poll_interval_seconds = poll_interval_seconds
        self.lease_seconds = lease_seconds
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds

    def _claim(self, limit: int) -> list[OutboxMessage]:
        with self.session_factory() as session:
            events = claim_outbox_events(
                session,
                self.lease_owner,
                limit=limit,
                lease_seconds=self.lease_seconds,
            )
            messages = [
                OutboxMessage(
                    id=event.id,
                    event_key=event.event_key,
                    event_type=event.event_type,
                    aggregate_type=event.aggregate_type,
                    aggregate_id=event.aggregate_id,
                    payload=deepcopy(event.payload),
                )
                for event in events
            ]
            session.commit()
            return messages

    def run_once(self, *, limit: int | None = None) -> int:
        """Attempt one serialized bounded batch and return messages attempted."""
        with self._run_lock:
            return self._run_once(limit=limit)

    def _run_once(self, *, limit: int | None = None) -> int:
        messages = self._claim(limit if limit is not None else self.batch_size)
        for message in messages:
            try:
                self.publisher.publish(message)
            except Exception as error:  # noqa: BLE001 - isolate transport failures per event
                # Do not persist or log exception text; providers may include credentials.
                safe_error = f"Publisher raised {type(error).__name__}"
                try:
                    with self.session_factory() as session:
                        fail_outbox_event(
                            session,
                            message.id,
                            self.lease_owner,
                            error=safe_error,
                            base_backoff_seconds=self.base_backoff_seconds,
                            max_backoff_seconds=self.max_backoff_seconds,
                        )
                        session.commit()
                except OutboxError:
                    logger.warning("Delivery lease lost while recording failure for %s", message.id)
            else:
                try:
                    with self.session_factory() as session:
                        mark_outbox_published(session, message.id, self.lease_owner)
                        session.commit()
                except OutboxError:
                    # The transport may have accepted the event. It can be redelivered;
                    # the publisher's event_key deduplication is therefore mandatory.
                    logger.warning("Delivery lease lost before acknowledgement for %s", message.id)
        return len(messages)

    def run_forever(self, stop_event: Event) -> None:
        """Poll until stopped; wait only when no messages were claimed."""
        while not stop_event.is_set():
            try:
                attempted = self.run_once()
            except Exception as error:  # noqa: BLE001 - keep the service loop alive
                logger.error("Outbox polling failed (%s)", type(error).__name__)
                attempted = 0
            if attempted == 0:
                stop_event.wait(self.poll_interval_seconds)
