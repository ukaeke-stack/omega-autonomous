"""Concurrent background task worker with lease heartbeats and graceful shutdown."""

from __future__ import annotations

import argparse
import logging
import os
import signal
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Event, Thread
from typing import Protocol
from uuid import UUID

from omega_autonomous.db import SessionLocal
from omega_autonomous.models import TaskRecord
from omega_autonomous.task_queue import (
    TaskQueueError,
    acknowledge_task_cancellation,
    claim_tasks,
    complete_task,
    fail_task,
    renew_lease,
)
from omega_autonomous.worker_identity import (
    WorkerAuthenticationError,
    authenticate_worker,
)
from sqlalchemy.orm import Session

logger = logging.getLogger("omega_autonomous.worker")


class TaskCancelled(Exception):
    """Raised by a cooperative handler after a cancellation request."""


class TaskDeadlineExceeded(TaskCancelled):
    """Raised when a task's execution deadline has elapsed."""


def _deadline_has_passed(deadline_at: datetime | None) -> bool:
    if deadline_at is None:
        return False
    # SQLite drops timezone metadata for DateTime(timezone=True); persisted values
    # are UTC, so restore UTC when a test/local SQLite connection returns naive data.
    if deadline_at.tzinfo is None or deadline_at.utcoffset() is None:
        deadline_at = deadline_at.replace(tzinfo=UTC)
    return datetime.now(UTC) >= deadline_at


@dataclass(frozen=True)
class TaskContext:
    task_id: UUID
    task_type: str
    payload: dict
    deadline_at: datetime | None
    lease_generation: int
    _cancellation_event: Event = field(repr=False, compare=False)

    @property
    def cancellation_requested(self) -> bool:
        return self._cancellation_event.is_set()

    @property
    def deadline_exceeded(self) -> bool:
        return _deadline_has_passed(self.deadline_at)

    def raise_if_cancelled(self) -> None:
        if self.deadline_exceeded:
            raise TaskDeadlineExceeded("Task execution deadline has elapsed")
        if self.cancellation_requested:
            raise TaskCancelled("Task cancellation was requested")


class TaskHandler(Protocol):
    def __call__(self, context: TaskContext) -> dict: ...


class TaskHandlerRegistry:
    """Explicit allowlist of task handlers available to this worker process."""

    def __init__(self) -> None:
        self._handlers: dict[str, TaskHandler] = {}

    def register(self, task_type: str, handler: TaskHandler) -> None:
        if (
            not task_type
            or len(task_type) > 100
            or not task_type[0].islower()
            or any(
                not (char.islower() or char.isdigit() or char in "_.-")
                for char in task_type
            )
        ):
            raise ValueError(
                "task_type must use lowercase letters, digits, dots, underscores or hyphens"
            )
        if task_type in self._handlers:
            raise ValueError(
                f"A handler is already registered for task type '{task_type}'"
            )
        self._handlers[task_type] = handler

    def get(self, task_type: str) -> TaskHandler | None:
        return self._handlers.get(task_type)

    def task_types(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))


def _diagnostic_echo(context: TaskContext) -> dict:
    """Non-side-effecting smoke-test handler; not an AI agent implementation."""
    context.raise_if_cancelled()
    message = context.payload.get("message", "Diagnostic worker completed.")
    return {"summary": str(message), "echo": context.payload}


def default_registry() -> TaskHandlerRegistry:
    registry = TaskHandlerRegistry()
    registry.register("diagnostic.echo", _diagnostic_echo)
    return registry


class WorkerRuntime:
    """Poll durable tasks, execute registered handlers and maintain worker leases."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        worker_id: str,
        worker_token: str,
        registry: TaskHandlerRegistry | None = None,
        concurrency: int = 2,
        poll_interval_seconds: float = 1.0,
        lease_seconds: int = 60,
        heartbeat_interval_seconds: float | None = None,
    ) -> None:
        if not worker_id or len(worker_id) > 64 or worker_id.strip() != worker_id:
            raise ValueError(
                "worker_id must contain 1-64 non-whitespace-padded characters"
            )
        if not worker_token or len(worker_token) > 200:
            raise ValueError("worker_token must contain 1-200 characters")
        if not 1 <= concurrency <= 32:
            raise ValueError("concurrency must be between 1 and 32")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if not 3 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 3 and 3600")
        heartbeat_interval = heartbeat_interval_seconds or lease_seconds / 3
        if not 0 < heartbeat_interval < lease_seconds:
            raise ValueError(
                "heartbeat interval must be positive and shorter than the lease"
            )

        self.session_factory = session_factory
        self.worker_id = worker_id
        self.worker_token = worker_token
        self.registry = registry or default_registry()
        self.concurrency = concurrency
        self.poll_interval_seconds = poll_interval_seconds
        self.lease_seconds = lease_seconds
        self.heartbeat_interval_seconds = heartbeat_interval

    def _claim(self, limit: int) -> list[tuple[UUID, int]]:
        with self.session_factory() as session:
            identity = authenticate_worker(session, self.worker_id, self.worker_token)
            if self.concurrency > identity.max_concurrency:
                raise WorkerAuthenticationError(
                    "Configured concurrency exceeds worker identity limit"
                )
            tasks = claim_tasks(
                session,
                self.worker_id,
                limit=limit,
                lease_seconds=self.lease_seconds,
                allowed_task_types=identity.allowed_task_types,
            )
            claimed = [(task.id, task.lease_generation) for task in tasks]
            session.commit()
            return claimed

    def run_once(self, *, limit: int | None = None) -> int:
        """Claim and execute one batch synchronously; useful for smoke tests."""
        requested_limit = self.concurrency if limit is None else limit
        if not 1 <= requested_limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        task_ids = self._claim(min(requested_limit, self.concurrency))
        for task_id, lease_generation in task_ids:
            self._execute(task_id, lease_generation)
        return len(task_ids)

    def run_forever(self, stop_event: Event) -> None:
        """Run a bounded concurrent worker pool until a graceful stop is requested."""
        active: set[Future] = set()
        with ThreadPoolExecutor(
            max_workers=self.concurrency,
            thread_name_prefix=f"omega-{self.worker_id}",
        ) as executor:
            while not stop_event.is_set():
                finished = {future for future in active if future.done()}
                for future in finished:
                    try:
                        future.result()
                    except Exception:
                        logger.exception(
                            "Worker execution thread terminated unexpectedly"
                        )
                    active.remove(future)

                available = self.concurrency - len(active)
                claimed: list[tuple[UUID, int]] = []
                if available > 0:
                    try:
                        claimed = self._claim(available)
                    except WorkerAuthenticationError:
                        logger.exception(
                            "Worker %s authentication failed; stopping runtime",
                            self.worker_id,
                        )
                        stop_event.set()
                        raise
                    except Exception:
                        logger.exception("Unable to claim tasks; polling will resume")

                    for task_id, lease_generation in claimed:
                        active.add(
                            executor.submit(self._execute, task_id, lease_generation)
                        )

                if not claimed:
                    stop_event.wait(self.poll_interval_seconds)

            # ThreadPoolExecutor waits for in-flight tasks; their heartbeats remain active.
            for future in active:
                try:
                    future.result()
                except Exception:
                    logger.exception("Worker execution failed during shutdown")

    def _execute(self, task_id: UUID, lease_generation: int) -> None:
        try:
            with self.session_factory() as session:
                authenticate_worker(session, self.worker_id, self.worker_token)
                task = session.get(TaskRecord, task_id)
                if (
                    task is None
                    or task.status != "executing"
                    or task.lease_owner != self.worker_id
                    or task.lease_generation != lease_generation
                ):
                    logger.warning(
                        "Task %s is no longer leased to this worker", task_id
                    )
                    return
                task_type = task.task_type
                payload = dict(task.payload)
                deadline_at = task.deadline_at
        except WorkerAuthenticationError:
            logger.warning(
                "Worker %s was revoked before task %s execution",
                self.worker_id,
                task_id,
            )
            return

        handler = self.registry.get(task_type)
        if handler is None:
            self._fail_without_retry(
                task_id,
                lease_generation,
                "handler_not_registered",
                f"No handler is registered for task type '{task_type}'",
            )
            return

        cancellation_event = Event()
        lease_lost_event = Event()
        heartbeat_stop = Event()
        context = TaskContext(
            task_id=task_id,
            task_type=task_type,
            payload=payload,
            deadline_at=deadline_at,
            lease_generation=lease_generation,
            _cancellation_event=cancellation_event,
        )

        heartbeat = Thread(
            target=self._heartbeat,
            args=(
                task_id,
                lease_generation,
                cancellation_event,
                lease_lost_event,
                heartbeat_stop,
            ),
            name=f"omega-heartbeat-{task_id}",
            daemon=True,
        )
        heartbeat.start()
        try:
            result = handler(context)
            if not isinstance(result, dict):
                raise TypeError("Task handlers must return a JSON object")
            if lease_lost_event.is_set():
                logger.warning(
                    "Discarding result for task %s after losing its lease", task_id
                )
                return

            with self.session_factory() as session:
                authenticate_worker(session, self.worker_id, self.worker_token)
                if cancellation_event.is_set():
                    acknowledge_task_cancellation(
                        session,
                        task_id,
                        self.worker_id,
                        lease_generation=lease_generation,
                    )
                else:
                    complete_task(
                        session,
                        task_id,
                        self.worker_id,
                        result,
                        lease_generation=lease_generation,
                    )
                session.commit()
        except WorkerAuthenticationError:
            lease_lost_event.set()
            cancellation_event.set()
            logger.warning(
                "Worker %s was revoked while executing task %s", self.worker_id, task_id
            )
            return
        except Exception as exc:  # noqa: BLE001 - convert arbitrary handler failures into task state
            if lease_lost_event.is_set():
                logger.warning("Not mutating task %s after its lease was lost", task_id)
                return
            self._record_handler_failure(
                task_id,
                lease_generation,
                exc,
                cancellation_event=cancellation_event,
            )
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=max(1.0, self.heartbeat_interval_seconds * 2))

    def _heartbeat(
        self,
        task_id: UUID,
        lease_generation: int,
        cancellation_event: Event,
        lease_lost_event: Event,
        stop_event: Event,
    ) -> None:
        while not stop_event.wait(self.heartbeat_interval_seconds):
            try:
                with self.session_factory() as session:
                    authenticate_worker(session, self.worker_id, self.worker_token)
                    task = session.get(TaskRecord, task_id)
                    if (
                        task is None
                        or task.status != "executing"
                        or task.lease_owner != self.worker_id
                        or task.lease_generation != lease_generation
                    ):
                        lease_lost_event.set()
                        cancellation_event.set()
                        return
                    if (
                        task.cancellation_requested_at is not None
                        or _deadline_has_passed(task.deadline_at)
                    ):
                        cancellation_event.set()
                    renew_lease(
                        session,
                        task_id,
                        self.worker_id,
                        lease_generation=lease_generation,
                        lease_seconds=self.lease_seconds,
                    )
                    session.commit()
            except (TaskQueueError, WorkerAuthenticationError):
                lease_lost_event.set()
                cancellation_event.set()
                logger.warning(
                    "Worker %s lost lease for task %s", self.worker_id, task_id
                )
                return
            except Exception:
                # A transient database error is retried on the next heartbeat.
                logger.exception("Heartbeat failed for task %s", task_id)

    def _fail_without_retry(
        self, task_id: UUID, lease_generation: int, code: str, message: str
    ) -> None:
        try:
            with self.session_factory() as session:
                authenticate_worker(session, self.worker_id, self.worker_token)
                fail_task(
                    session,
                    task_id,
                    self.worker_id,
                    lease_generation=lease_generation,
                    error_code=code,
                    error_message=message,
                    retryable=False,
                )
                session.commit()
        except (TaskQueueError, WorkerAuthenticationError):
            logger.warning("Could not mark unhandled task %s as failed", task_id)

    def _record_handler_failure(
        self,
        task_id: UUID,
        lease_generation: int,
        error: Exception,
        *,
        cancellation_event: Event,
    ) -> None:
        # Exception messages are deliberately excluded to avoid persisting secrets.
        if isinstance(error, TaskDeadlineExceeded):
            error_code = "task_deadline_exceeded"
        elif isinstance(error, TaskCancelled):
            error_code = "handler_cancelled"
        else:
            error_code = "handler_error"
        error_message = f"Task handler raised {type(error).__name__}"
        try:
            with self.session_factory() as session:
                authenticate_worker(session, self.worker_id, self.worker_token)
                fail_task(
                    session,
                    task_id,
                    self.worker_id,
                    lease_generation=lease_generation,
                    error_code=error_code,
                    error_message=error_message,
                    retryable=not isinstance(error, TaskCancelled),
                )
                session.commit()
        except (TaskQueueError, WorkerAuthenticationError):
            if cancellation_event.is_set():
                logger.info(
                    "Task %s was cancelled or its lease expired during failure handling",
                    task_id,
                )
            else:
                logger.warning("Could not record failure for task %s", task_id)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="OMEGA AUTONOMOUS background task worker"
    )
    parser.add_argument("--worker-id", default=os.environ.get("OMEGA_WORKER_ID"))
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--lease-seconds", type=int, default=60)
    args = parser.parse_args()
    worker_token = os.environ.get("OMEGA_WORKER_TOKEN")
    if not args.worker_id:
        parser.error("--worker-id or OMEGA_WORKER_ID is required")
    if not worker_token:
        parser.error("OMEGA_WORKER_TOKEN is required")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    stop_event = Event()

    def request_stop(_signal_number: int, _frame: object) -> None:
        logger.info("Graceful worker shutdown requested")
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    runtime = WorkerRuntime(
        SessionLocal,
        worker_id=args.worker_id,
        worker_token=worker_token,
        concurrency=args.concurrency,
        poll_interval_seconds=args.poll_interval,
        lease_seconds=args.lease_seconds,
    )
    logger.info(
        "Starting worker %s with concurrency %s and handlers %s",
        args.worker_id,
        args.concurrency,
        runtime.registry.task_types(),
    )
    runtime.run_forever(stop_event)


if __name__ == "__main__":
    main()
