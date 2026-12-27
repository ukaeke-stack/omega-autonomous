"""Leased transactional-outbox delivery to an explicitly configured publisher.

Delivery is at-least-once. Publishers must deduplicate using the stable event_key
because a successful publish followed by a lost acknowledgement can cause redelivery.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from threading import Event, Thread
from typing import Protocol
from uuid import UUID

from sqlalchemy.orm import Session

from omega_autonomous.outbox import (
    OutboxError,
    claim_outbox_events,
    fail_outbox_event,
    mark_outbox_published,
    renew_outbox_lease,
)

logger = logging.getLogger("omega_autonomous.dispatcher")


@dataclass(frozen=True)
class OutboxMessage:
    """Snapshot passed to a publisher outside the database transaction."""

    id: UUID
    event_key: str
    event_type: str
    aggregate_type: str
    aggregate_id: str
    lease_generation: int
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
                self.dispatcher_id,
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
                    lease_generation=event.lease_generation,
                    payload=deepcopy(event.payload),
                )
                for event in events
            ]
            session.commit()
            return messages

    def _renew_until_stopped(
        self,
        message: OutboxMessage,
        stop_event: Event,
        lease_lost: Event,
    ) -> None:
        interval = max(0.1, self.lease_seconds / 3)
        while not stop_event.wait(interval):
            try:
                with self.session_factory() as session:
                    renew_outbox_lease(
                        session,
                        message.id,
                        self.dispatcher_id,
                        lease_generation=message.lease_generation,
                        lease_seconds=self.lease_seconds,
                    )
                    session.commit()
            except OutboxError:
                lease_lost.set()
                logger.warning("Outbox lease lost during publish for %s", message.id)
                return
            except Exception as error:  # noqa: BLE001 - fail closed on heartbeat errors
                lease_lost.set()
                logger.error("Outbox lease renewal failed (%s)", type(error).__name__)
                return

    def run_once(self, *, limit: int | None = None) -> int:
        """Attempt one bounded batch and return the number of messages attempted."""
        messages = self._claim(limit if limit is not None else self.batch_size)
        for message in messages:
            stop_heartbeat = Event()
            lease_lost = Event()
            heartbeat = Thread(
                target=self._renew_until_stopped,
                args=(message, stop_heartbeat, lease_lost),
                name=f"outbox-lease-{message.id}",
                daemon=True,
            )
            heartbeat.start()
            publish_error: Exception | None = None
            try:
                self.publisher.publish(message)
            except Exception as error:  # noqa: BLE001 - isolate transport failures per event
                publish_error = error
            finally:
                stop_heartbeat.set()
                heartbeat.join()

            if lease_lost.is_set():
                # A remote publish may have succeeded. Leave reconciliation to a
                # later delivery; the publisher must deduplicate by event_key.
                continue

            if publish_error is not None:
                safe_error = f"Publisher raised {type(publish_error).__name__}"
                try:
                    with self.session_factory() as session:
                        fail_outbox_event(
                            session,
                            message.id,
                            self.dispatcher_id,
                            lease_generation=message.lease_generation,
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
                        mark_outbox_published(
                            session,
                            message.id,
                            self.dispatcher_id,
                            lease_generation=message.lease_generation,
                        )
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
