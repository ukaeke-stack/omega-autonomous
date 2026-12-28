"""At-least-once transactional outbox dispatch with explicit consumers.

Consumers must be idempotent by message.event_key. A consumer may commit its
side effect before the dispatcher acknowledges publication; a crash in that
window causes redelivery. This runtime never marks an event published before
the consumer returns successfully.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import Event, Lock
from types import MappingProxyType
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from omega_autonomous.models import OutboxEventRecord
from omega_autonomous.outbox import (
    OutboxError,
    claim_outbox_events,
    fail_outbox_event,
    mark_outbox_published,
    renew_outbox_lease,
)

logger = logging.getLogger("omega_autonomous.outbox_dispatcher")


@dataclass(frozen=True)
class OutboxMessage:
    """Immutable event envelope delivered to a registered consumer."""

    id: UUID
    event_key: str
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: Mapping[str, object]
    attempt: int
    lease_generation: int


class OutboxConsumer(Protocol):
    def __call__(self, message: OutboxMessage) -> None: ...


class OutboxConsumerRegistry:
    """Explicit allowlist of event consumers available to a dispatcher."""

    def __init__(self) -> None:
        self._consumers: dict[str, OutboxConsumer] = {}

    def register(self, event_type: str, consumer: OutboxConsumer) -> None:
        if (
            not event_type
            or len(event_type) > 100
            or event_type.strip() != event_type
            or any(char.isspace() for char in event_type)
        ):
            raise ValueError("event_type must contain 1-100 non-whitespace characters")
        if event_type in self._consumers:
            raise ValueError(f"A consumer is already registered for event type '{event_type}'")
        if not callable(consumer):
            raise TypeError("consumer must be callable")
        self._consumers[event_type] = consumer

    def get(self, event_type: str) -> OutboxConsumer | None:
        return self._consumers.get(event_type)

    def event_types(self) -> tuple[str, ...]:
        return tuple(sorted(self._consumers))


@dataclass(frozen=True)
class DispatchBatchResult:
    claimed: int = 0
    published: int = 0
    retried: int = 0
    failed: int = 0
    lease_lost: int = 0


class OutboxDispatcher:
    """Lease, deliver and acknowledge events using explicit local consumers."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        dispatcher_id: str,
        registry: OutboxConsumerRegistry,
        batch_size: int = 20,
        lease_seconds: int = 60,
        base_backoff_seconds: int = 5,
        max_backoff_seconds: int = 300,
    ) -> None:
        if not dispatcher_id or len(dispatcher_id) > 150 or dispatcher_id.strip() != dispatcher_id:
            raise ValueError("dispatcher_id must contain 1-150 non-whitespace-padded characters")
        if not 1 <= batch_size <= 100:
            raise ValueError("batch_size must be between 1 and 100")
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if base_backoff_seconds < 1 or max_backoff_seconds < base_backoff_seconds:
            raise ValueError("backoff limits must be positive and maximum must be >= base")
        self.session_factory = session_factory
        self.dispatcher_id = dispatcher_id
        # A process-unique token prevents a restarted process from reusing an old lease.
        self.lease_owner = f"{dispatcher_id}:{uuid4().hex}"
        self.registry = registry
        self.batch_size = batch_size
        self.lease_seconds = lease_seconds
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        # Prevent concurrent calls from one instance reclaiming its own expired work.
        self._dispatch_lock = Lock()

    @staticmethod
    def _freeze(value: object) -> object:
        if isinstance(value, dict):
            frozen = {key: OutboxDispatcher._freeze(item) for key, item in value.items()}
            return MappingProxyType(frozen)
        if isinstance(value, list):
            return tuple(OutboxDispatcher._freeze(item) for item in value)
        return value

    @staticmethod
    def _message(event: OutboxEventRecord) -> OutboxMessage:
        return OutboxMessage(
            id=event.id,
            event_key=event.event_key,
            event_type=event.event_type,
            aggregate_type=event.aggregate_type,
            aggregate_id=event.aggregate_id,
            payload=OutboxDispatcher._freeze(event.payload),
            attempt=event.attempt_count,
            lease_generation=event.lease_generation,
        )

    def dispatch_once(self) -> DispatchBatchResult:
        """Claim a committed batch, invoke consumers, then acknowledge each result."""
        with self._dispatch_lock:
            return self._dispatch_once()

    def _dispatch_once(self) -> DispatchBatchResult:
        with self.session_factory() as session:
            events = claim_outbox_events(
                session,
                self.lease_owner,
                limit=self.batch_size,
                lease_seconds=self.lease_seconds,
            )
            messages = [self._message(event) for event in events]
            session.commit()

        published = retried = failed = lease_lost = 0
        for message in messages:
            try:
                with self.session_factory() as session:
                    renew_outbox_lease(
                        session,
                        message.id,
                        self.lease_owner,
                        lease_generation=message.lease_generation,
                        lease_seconds=self.lease_seconds,
                    )
                    session.commit()
            except OutboxError:
                lease_lost += 1
                logger.warning("Outbox lease expired before delivery: %s", message.event_key)
                continue

            consumer = self.registry.get(message.event_type)
            if consumer is None:
                error = "consumer_not_registered"
                retryable = False
            else:
                try:
                    consumer(message)
                except Exception as exc:  # noqa: BLE001 - isolate consumer failures
                    error = f"consumer_error:{type(exc).__name__}"
                    retryable = True
                    logger.warning(
                        "Outbox consumer failed for event %s (%s)",
                        message.event_key,
                        type(exc).__name__,
                    )
                else:
                    try:
                        with self.session_factory() as session:
                            mark_outbox_published(
                                session,
                                message.id,
                                self.lease_owner,
                                lease_generation=message.lease_generation,
                            )
                            session.commit()
                        published += 1
                    except OutboxError:
                        lease_lost += 1
                        logger.warning(
                            "Outbox lease lost before acknowledgement: %s", message.event_key
                        )
                    continue

            try:
                with self.session_factory() as session:
                    event = fail_outbox_event(
                        session,
                        message.id,
                        self.lease_owner,
                        lease_generation=message.lease_generation,
                        error=error,
                        retryable=retryable,
                        base_backoff_seconds=self.base_backoff_seconds,
                        max_backoff_seconds=self.max_backoff_seconds,
                    )
                    session.commit()
                if event.status == "failed":
                    failed += 1
                else:
                    retried += 1
            except OutboxError:
                lease_lost += 1
                logger.warning("Outbox lease lost while recording failure: %s", message.event_key)

        return DispatchBatchResult(
            claimed=len(messages),
            published=published,
            retried=retried,
            failed=failed,
            lease_lost=lease_lost,
        )

    def run_forever(self, stop_event: Event, *, poll_interval_seconds: float = 1.0) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        while not stop_event.is_set():
            try:
                result = self.dispatch_once()
                if result.claimed == 0:
                    stop_event.wait(poll_interval_seconds)
            except Exception:
                logger.exception("Outbox dispatch batch failed; polling will resume")
                stop_event.wait(poll_interval_seconds)
