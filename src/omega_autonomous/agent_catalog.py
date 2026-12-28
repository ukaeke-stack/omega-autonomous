"""Transactional persistence and validation for versioned agent definitions.

The catalogue is configuration, not proof that an agent has a working handler.
Execution limits are stored for later scheduler enforcement; this module does
not claim to enforce worker concurrency or provider/model budgets.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from omega_autonomous.agent_models import (
    AgentDefinitionRecord,
    AgentDefinitionVersionRecord,
)
from omega_autonomous.models import AuditEventRecord
from omega_autonomous.orchestrator import AgentDefinition, AgentRegistry

_AGENT_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_TASK_TYPE = re.compile(r"^[a-z][a-z0-9_.-]{0,99}$")


class AgentCatalogError(ValueError):
    """Raised when an agent definition is invalid or cannot be changed safely."""


class AgentAlreadyExists(AgentCatalogError):
    """Raised when an agent identity is already registered."""


class AgentVersionConflict(AgentCatalogError):
    """Raised when an update was based on a stale agent definition version."""


def _validate_text(value: str, field: str, maximum: int, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise AgentCatalogError(f"{field} must be a string of at most {maximum} characters")
    if not allow_empty and not value.strip():
        raise AgentCatalogError(f"{field} must not be empty")
    if value.strip() != value:
        raise AgentCatalogError(f"{field} must not contain surrounding whitespace")
    return value


def _validate_definition(
    *,
    agent_id: str,
    display_name: str,
    description: str,
    task_types: Iterable[str],
    enabled: bool,
    max_concurrency: int,
    max_attempts: int,
) -> list[str]:
    if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
        raise AgentCatalogError("agent_id must be a lowercase stable identifier")
    _validate_text(display_name, "display_name", 120)
    _validate_text(description, "description", 1000, allow_empty=True)
    if not isinstance(enabled, bool):
        raise AgentCatalogError("enabled must be a boolean")
    if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int):
        raise AgentCatalogError("max_concurrency must be an integer")
    if not 1 <= max_concurrency <= 32:
        raise AgentCatalogError("max_concurrency must be between 1 and 32")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise AgentCatalogError("max_attempts must be an integer")
    if not 1 <= max_attempts <= 10:
        raise AgentCatalogError("max_attempts must be between 1 and 10")
    if isinstance(task_types, (str, bytes)):
        raise AgentCatalogError("task_types must be a collection of task type identifiers")
    try:
        values = list(task_types)
    except TypeError as exc:
        raise AgentCatalogError("task_types must be iterable") from exc
    if not values or any(
        not isinstance(item, str) or not _TASK_TYPE.fullmatch(item) for item in values
    ):
        raise AgentCatalogError("task_types must contain valid lowercase task type identifiers")
    if len(values) != len(set(values)):
        raise AgentCatalogError("task_types must not contain duplicates")
    return sorted(values)



def _record_definition_version(
    session: Session,
    record: AgentDefinitionRecord,
    *,
    actor_id: str,
    created_at: datetime,
) -> AgentDefinitionVersionRecord:
    """Persist a complete snapshot for the current definition version."""
    snapshot = AgentDefinitionVersionRecord(
        agent_id=record.agent_id,
        version=record.version,
        display_name=record.display_name,
        description=record.description,
        enabled=record.enabled,
        task_types=list(record.task_types),
        max_concurrency=record.max_concurrency,
        max_attempts=record.max_attempts,
        actor_id=actor_id,
        created_at=created_at,
    )
    session.add(snapshot)
    session.flush()
    return snapshot


def register_agent(
    session: Session,
    *,
    agent_id: str,
    display_name: str,
    task_types: Iterable[str],
    actor_id: str,
    description: str = "",
    enabled: bool = False,
    max_concurrency: int = 1,
    max_attempts: int = 3,
    now: datetime | None = None,
) -> AgentDefinitionRecord:
    """Create a disabled-by-default agent definition; caller owns the transaction."""
    _validate_text(actor_id, "actor_id", 200)
    types = _validate_definition(
        agent_id=agent_id,
        display_name=display_name,
        description=description,
        task_types=task_types,
        enabled=enabled,
        max_concurrency=max_concurrency,
        max_attempts=max_attempts,
    )
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise AgentCatalogError("Agent timestamps must be timezone-aware")
    if session.scalar(
        select(AgentDefinitionRecord.id).where(AgentDefinitionRecord.agent_id == agent_id)
    ):
        raise AgentAlreadyExists(f"Agent '{agent_id}' is already registered")

    record = AgentDefinitionRecord(
        agent_id=agent_id,
        display_name=display_name,
        description=description,
        version=1,
        enabled=enabled,
        task_types=types,
        max_concurrency=max_concurrency,
        max_attempts=max_attempts,
        created_at=current,
        updated_at=current,
    )
    session.add(record)
    session.flush()
    _record_definition_version(session, record, actor_id=actor_id, created_at=current)
    session.add(
        AuditEventRecord(
            event_type="agent.registered",
            actor=f"operator:{actor_id}",
            resource_type="agent",
            resource_id=agent_id,
            details={
                "version": 1,
                "enabled": enabled,
                "task_types": types,
                "max_concurrency": max_concurrency,
                "max_attempts": max_attempts,
            },
            created_at=current,
        )
    )
    session.flush()
    return record


def update_agent(
    session: Session,
    agent_id: str,
    *,
    expected_version: int,
    display_name: str,
    task_types: Iterable[str],
    actor_id: str,
    description: str = "",
    enabled: bool = False,
    max_concurrency: int = 1,
    max_attempts: int = 3,
    now: datetime | None = None,
) -> AgentDefinitionRecord:
    """Replace a definition using optimistic version fencing and an audit event."""
    _validate_text(actor_id, "actor_id", 200)
    if (
        isinstance(expected_version, bool)
        or not isinstance(expected_version, int)
        or expected_version < 1
    ):
        raise AgentCatalogError("expected_version must be a positive integer")
    types = _validate_definition(
        agent_id=agent_id,
        display_name=display_name,
        description=description,
        task_types=task_types,
        enabled=enabled,
        max_concurrency=max_concurrency,
        max_attempts=max_attempts,
    )
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise AgentCatalogError("Agent timestamps must be timezone-aware")
    record = session.scalar(
        select(AgentDefinitionRecord)
        .where(AgentDefinitionRecord.agent_id == agent_id)
        .with_for_update()
    )
    if record is None:
        raise AgentCatalogError(f"Agent '{agent_id}' is not registered")
    if record.version != expected_version:
        raise AgentVersionConflict(
            f"Agent '{agent_id}' is at version {record.version}, not {expected_version}"
        )

    previous = {
        "version": record.version,
        "enabled": record.enabled,
        "task_types": list(record.task_types),
        "max_concurrency": record.max_concurrency,
        "max_attempts": record.max_attempts,
    }
    record.display_name = display_name
    record.description = description
    record.task_types = types
    record.enabled = enabled
    record.max_concurrency = max_concurrency
    record.max_attempts = max_attempts
    record.version += 1
    record.updated_at = current
    _record_definition_version(session, record, actor_id=actor_id, created_at=current)
    session.add(
        AuditEventRecord(
            event_type="agent.definition_updated",
            actor=f"operator:{actor_id}",
            resource_type="agent",
            resource_id=agent_id,
            details={
                "previous": previous,
                "current": {
                    "version": record.version,
                    "enabled": enabled,
                    "task_types": types,
                    "max_concurrency": max_concurrency,
                    "max_attempts": max_attempts,
                },
            },
            created_at=current,
        )
    )
    session.flush()
    return record


def get_agent(session: Session, agent_id: str) -> AgentDefinitionRecord | None:
    return session.scalar(
        select(AgentDefinitionRecord).where(AgentDefinitionRecord.agent_id == agent_id)
    )


def list_agents(session: Session, *, include_disabled: bool = True) -> list[AgentDefinitionRecord]:
    statement = select(AgentDefinitionRecord).order_by(AgentDefinitionRecord.agent_id)
    if not include_disabled:
        statement = statement.where(AgentDefinitionRecord.enabled.is_(True))
    return list(session.scalars(statement).all())


def load_agent_registry(session: Session) -> AgentRegistry:
    """Build a planning registry from persisted enabled definitions."""
    records = list_agents(session, include_disabled=False)
    return AgentRegistry(
        tuple(
            AgentDefinition(
                agent_id=record.agent_id,
                task_types=frozenset(record.task_types),
                enabled=record.enabled,
                version=record.version,
                max_concurrency=record.max_concurrency,
                max_attempts=record.max_attempts,
            )
            for record in records
        )
    )


def list_agent_versions(
    session: Session,
    agent_id: str,
) -> list[AgentDefinitionVersionRecord]:
    """Return definition snapshots in ascending version order."""
    return list(
        session.scalars(
            select(AgentDefinitionVersionRecord)
            .where(AgentDefinitionVersionRecord.agent_id == agent_id)
            .order_by(AgentDefinitionVersionRecord.version)
        ).all()
    )
