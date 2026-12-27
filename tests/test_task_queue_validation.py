from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from omega_autonomous.models import Base
from omega_autonomous.task_queue import claim_tasks, fail_task


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.mark.parametrize("worker_id", ["", " ", " worker", "worker ", "w" * 201])
def test_claim_rejects_invalid_worker_ids(session: Session, worker_id: str) -> None:
    with pytest.raises(ValueError, match="worker_id"):
        claim_tasks(session, worker_id)


@pytest.mark.parametrize("limit", [0, -1, 101])
def test_claim_rejects_out_of_range_batch_limits(session: Session, limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        claim_tasks(session, "worker-a", limit=limit)


@pytest.mark.parametrize("lease_seconds", [0, -1, 3601])
def test_claim_rejects_out_of_range_leases(session: Session, lease_seconds: int) -> None:
    with pytest.raises(ValueError, match="lease_seconds"):
        claim_tasks(session, "worker-a", lease_seconds=lease_seconds)


def test_claim_rejects_naive_timestamps(session: Session) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        claim_tasks(session, "worker-a", now=datetime(2026, 12, 27, 12))


def test_failure_rejects_invalid_error_fields(session: Session) -> None:
    from uuid import uuid4

    from omega_autonomous.task_queue import TaskQueueError

    # The lease lookup is intentionally not reached: malformed diagnostic data
    # must be rejected before attempting to mutate a task.
    with pytest.raises(ValueError, match="error_code"):
        fail_task(
            session,
            uuid4(),
            "worker-a",
            error_code="",
            error_message="failure",
            now=datetime(2026, 12, 27, 12, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="error_message"):
        fail_task(
            session,
            uuid4(),
            "worker-a",
            error_code="failure",
            error_message="",
            now=datetime(2026, 12, 27, 12, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="backoff limits"):
        fail_task(
            session,
            uuid4(),
            "worker-a",
            error_code="failure",
            error_message="failure",
            base_backoff_seconds=10,
            max_backoff_seconds=9,
            now=datetime(2026, 12, 27, 12, tzinfo=UTC),
        )
