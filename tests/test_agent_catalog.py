from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from omega_autonomous.agent_catalog import (
    AgentAlreadyExists,
    AgentCatalogError,
    AgentVersionConflict,
    get_agent,
    list_agents,
    list_agent_versions,
    load_agent_registry,
    register_agent,
    update_agent,
)
from omega_autonomous.agent_models import AgentDefinitionRecord, AgentDefinitionVersionRecord
from omega_autonomous.models import AuditEventRecord, Base


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def register(session: Session, **overrides) -> AgentDefinitionRecord:
    values = {
        "agent_id": "research-agent",
        "display_name": "Research Agent",
        "description": "Collects source-backed public information.",
        "task_types": ["research.collect", "research.summarise"],
        "actor_id": "test-operator",
    }
    values.update(overrides)
    return register_agent(session, **values)


def test_registration_is_disabled_by_default_and_audited(session: Session) -> None:
    now = datetime(2026, 12, 28, 10, tzinfo=UTC)

    record = register(session, now=now)

    assert record.version == 1
    assert record.enabled is False
    assert record.task_types == ["research.collect", "research.summarise"]
    assert record.max_concurrency == 1
    assert record.max_attempts == 3
    event = session.scalar(
        select(AuditEventRecord).where(AuditEventRecord.resource_id == record.agent_id)
    )
    assert event is not None
    assert event.event_type == "agent.registered"
    assert event.actor == "operator:test-operator"


def test_duplicate_agent_identity_is_rejected(session: Session) -> None:
    register(session)

    with pytest.raises(AgentAlreadyExists, match="already registered"):
        register(session)


def test_registration_validates_capabilities_and_limits(session: Session) -> None:
    with pytest.raises(AgentCatalogError, match="task_types"):
        register(session, task_types=["Bad Task Type"])

    with pytest.raises(AgentCatalogError, match="max_concurrency"):
        register(session, max_concurrency=33)

    with pytest.raises(AgentCatalogError, match="max_attempts"):
        register(session, max_attempts=0)


def test_update_uses_optimistic_version_and_audits_change(session: Session) -> None:
    record = register(session)

    updated = update_agent(
        session,
        record.agent_id,
        expected_version=1,
        display_name="Research and Analysis Agent",
        description="Updated scope.",
        task_types=["research.collect", "research.analyse"],
        enabled=True,
        max_concurrency=4,
        max_attempts=5,
        actor_id="admin",
    )

    assert updated.version == 2
    assert updated.enabled is True
    assert updated.task_types == ["research.analyse", "research.collect"]
    assert updated.max_concurrency == 4
    assert updated.max_attempts == 5
    event = session.scalar(
        select(AuditEventRecord).where(
            AuditEventRecord.event_type == "agent.definition_updated"
        )
    )
    assert event is not None
    assert event.details["previous"]["version"] == 1
    assert event.details["current"]["version"] == 2


def test_stale_update_is_rejected_without_mutation(session: Session) -> None:
    record = register(session)
    update_agent(
        session,
        record.agent_id,
        expected_version=1,
        display_name="Research Agent v2",
        task_types=["research.collect"],
        actor_id="admin",
    )

    with pytest.raises(AgentVersionConflict, match="not 1"):
        update_agent(
            session,
            record.agent_id,
            expected_version=1,
            display_name="Stale write",
            task_types=["research.collect"],
            actor_id="admin",
        )

    current = get_agent(session, record.agent_id)
    assert current is not None
    assert current.version == 2
    assert current.display_name == "Research Agent v2"


def test_disabled_agents_are_excluded_from_planning_registry(session: Session) -> None:
    register(session)
    register(
        session,
        agent_id="qa-agent",
        display_name="Quality Agent",
        task_types=["quality.check"],
        enabled=True,
    )

    records = list_agents(session)
    enabled_records = list_agents(session, include_disabled=False)
    registry = load_agent_registry(session)

    assert len(records) == 2
    assert [record.agent_id for record in enabled_records] == ["qa-agent"]
    assert registry.get("research-agent") is None
    assert registry.get("qa-agent") is not None
    assert registry.get("qa-agent").version == 1


def test_registry_carries_versioned_execution_limits(session: Session) -> None:
    register(
        session,
        enabled=True,
        max_concurrency=7,
        max_attempts=4,
    )

    definition = load_agent_registry(session).get("research-agent")

    assert definition is not None
    assert definition.max_concurrency == 7
    assert definition.max_attempts == 4
    assert definition.version == 1


def test_update_unknown_agent_is_rejected(session: Session) -> None:
    with pytest.raises(AgentCatalogError, match="not registered"):
        update_agent(
            session,
            "missing-agent",
            expected_version=1,
            display_name="Missing",
            task_types=["research.collect"],
            actor_id="admin",
        )



def test_definition_versions_preserve_complete_immutable_snapshots(session: Session) -> None:
    registered = register(session)
    original_snapshot = list_agent_versions(session, registered.agent_id)[0]

    update_agent(
        session,
        registered.agent_id,
        expected_version=1,
        display_name="Research and Analysis Agent",
        description="Updated scope.",
        task_types=["research.collect", "research.analyse"],
        enabled=True,
        max_concurrency=4,
        max_attempts=5,
        actor_id="admin",
    )

    versions = list_agent_versions(session, registered.agent_id)
    assert [item.version for item in versions] == [1, 2]
    assert original_snapshot.display_name == "Research Agent"
    assert original_snapshot.description == "Collects source-backed public information."
    assert original_snapshot.enabled is False
    assert original_snapshot.task_types == ["research.collect", "research.summarise"]
    assert original_snapshot.max_concurrency == 1
    assert original_snapshot.max_attempts == 3
    assert original_snapshot.actor_id == "test-operator"
    assert versions[1].display_name == "Research and Analysis Agent"
    assert versions[1].enabled is True
    assert versions[1].actor_id == "admin"


def test_definition_version_history_is_scoped_to_agent(session: Session) -> None:
    first = register(session)
    register(
        session,
        agent_id="qa-agent",
        display_name="Quality Agent",
        task_types=["quality.check"],
    )

    assert [item.agent_id for item in list_agent_versions(session, first.agent_id)] == [
        first.agent_id
    ]
    assert session.scalar(
        select(AgentDefinitionVersionRecord).where(
            AgentDefinitionVersionRecord.agent_id == "qa-agent"
        )
    ) is not None
