from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from omega_autonomous.dependency_models import ObjectivePlanRecord, TaskDependencyRecord
from omega_autonomous.models import Base, ObjectiveRecord, OutboxEventRecord, TaskRecord
from omega_autonomous.orchestrator import (
    AgentDefinition,
    AgentRegistry,
    ExecutionPlan,
    Orchestrator,
    PlanStep,
    PlanningError,
    persist_execution_plan,
    validate_execution_plan,
)
from omega_autonomous.task_queue import claim_tasks


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def registry():
    return AgentRegistry(
        (
            AgentDefinition(
                agent_id="research-agent",
                task_types=frozenset({"research.collect", "research.summarise"}),
            ),
            AgentDefinition(
                agent_id="qa-agent",
                task_types=frozenset({"quality.check"}),
            ),
        )
    )


def make_objective(session):
    objective = ObjectiveRecord(
        description="Research a market and verify the resulting report.",
        requested_by="test",
        status="queued",
    )
    session.add(objective)
    session.flush()
    return objective


def plan_for(objective_id):
    return ExecutionPlan(
        objective_id=objective_id,
        planner_id="test-planner",
        steps=(
            PlanStep(
                step_id="collect",
                agent_id="research-agent",
                task_type="research.collect",
                payload={"query": "public market information"},
            ),
            PlanStep(
                step_id="summarise",
                agent_id="research-agent",
                task_type="research.summarise",
                payload={"format": "evidence_report"},
                depends_on=("collect",),
            ),
            PlanStep(
                step_id="quality",
                agent_id="qa-agent",
                task_type="quality.check",
                payload={"check": "source_integrity"},
                depends_on=("summarise",),
            ),
        ),
    )


def test_plan_validation_rejects_cycles_and_unknown_dependencies(session):
    objective = make_objective(session)
    base = plan_for(objective.id)
    cycle = ExecutionPlan(
        objective_id=objective.id,
        steps=(
            PlanStep("first", "research-agent", "research.collect", {}, ("second",)),
            PlanStep("second", "research-agent", "research.summarise", {}, ("first",)),
        ),
    )
    with pytest.raises(PlanningError, match="cycle"):
        validate_execution_plan(cycle, registry())

    unknown = ExecutionPlan(
        objective_id=objective.id,
        steps=(
            PlanStep("first", "research-agent", "research.collect", {}, ("missing",)),
        ),
    )
    with pytest.raises(PlanningError, match="unknown step"):
        validate_execution_plan(unknown, registry())

    assert validate_execution_plan(base, registry()) == ("collect", "summarise", "quality")


def test_plan_validation_enforces_registered_agent_capabilities(session):
    objective = make_objective(session)
    plan = ExecutionPlan(
        objective_id=objective.id,
        steps=(PlanStep("collect", "qa-agent", "research.collect", {}),),
    )
    with pytest.raises(PlanningError, match="not authorised"):
        validate_execution_plan(plan, registry())


def test_plan_persists_revision_tasks_edges_and_outbox_events(session):
    objective = make_objective(session)
    plan = plan_for(objective.id)

    record = persist_execution_plan(session, plan, registry())

    assert record.revision == 1
    assert record.status == "accepted"
    assert len(record.plan["steps"]) == 3
    tasks = session.scalars(
        select(TaskRecord).where(TaskRecord.objective_id == objective.id)
    ).all()
    assert len(tasks) == 3
    assert session.scalar(select(TaskDependencyRecord.id)) is not None
    assert objective.status == "planned"
    assert session.scalar(select(ObjectivePlanRecord.id)) == record.id
    events = session.scalars(select(OutboxEventRecord)).all()
    assert sum(event.event_type == "task.planned" for event in events) == 3
    assert sum(event.event_type == "objective.plan_accepted" for event in events) == 1
    assert all(event.event_type != "task.accepted" for event in events)


def test_downstream_task_waits_for_independent_verification(session):
    objective = make_objective(session)
    record = persist_execution_plan(session, plan_for(objective.id), registry())
    task_ids = {
        item["step_id"]: item["task_id"] for item in record.plan["steps"]
    }
    now = datetime.now(UTC)

    first_batch = claim_tasks(session, "worker-a", limit=10, now=now)
    assert [str(task.id) for task in first_batch] == [task_ids["collect"]]
    first = session.get(TaskRecord, UUID(task_ids["collect"]))
    first.status = "completed"
    session.flush()

    # A worker-reported completion is insufficient to unlock the next step.
    assert claim_tasks(session, "worker-b", limit=10, now=now) == []

    first.status = "verified"
    session.flush()
    second_batch = claim_tasks(session, "worker-b", limit=10, now=now)
    assert [str(task.id) for task in second_batch] == [task_ids["summarise"]]


def test_failed_prerequisite_terminally_fails_downstream_task(session):
    objective = make_objective(session)
    record = persist_execution_plan(session, plan_for(objective.id), registry())
    task_ids = {item["step_id"]: item["task_id"] for item in record.plan["steps"]}
    first = session.get(TaskRecord, UUID(task_ids["collect"]))
    first.status = "failed"
    session.flush()

    claimed = claim_tasks(session, "worker-a", limit=10)

    assert claimed == []
    downstream = session.get(TaskRecord, UUID(task_ids["summarise"]))
    final = session.get(TaskRecord, UUID(task_ids["quality"]))
    assert downstream.status == "failed"
    assert downstream.error_code == "dependency_failed"
    assert final.status == "failed"
    assert final.error_code == "dependency_failed"


def test_objective_plan_replacement_is_rejected_until_reconciliation_exists(session):
    objective = make_objective(session)
    plan = plan_for(objective.id)
    persist_execution_plan(session, plan, registry())

    with pytest.raises(PlanningError, match="replacement is not yet supported"):
        persist_execution_plan(session, plan, registry())



def test_orchestrator_calls_planner_outside_persistence_and_commits_plan(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'orchestrator.sqlite'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        objective = make_objective(session)
        objective_id = objective.id
        session.commit()

    class TestPlanner:
        def build_plan(self, objective, _registry):
            return plan_for(objective.id)

    outcome = Orchestrator(factory, TestPlanner(), registry()).plan_objective(objective_id)

    assert outcome.objective_id == objective_id
    assert outcome.revision == 1
    assert outcome.step_count == 3
    with factory() as session:
        assert session.get(ObjectivePlanRecord, outcome.plan_id) is not None
        assert len(
            session.scalars(
                select(TaskRecord).where(TaskRecord.objective_id == objective_id)
            ).all()
        ) == 3
    Base.metadata.drop_all(engine)
    engine.dispose()



def test_plan_validation_bounds_step_count_and_payload_size(session):
    objective = make_objective(session)
    too_many = ExecutionPlan(
        objective_id=objective.id,
        steps=tuple(
            PlanStep(
                step_id=f"step-{index}",
                agent_id="research-agent",
                task_type="research.collect",
                payload={},
            )
            for index in range(101)
        ),
    )
    with pytest.raises(PlanningError, match="100 steps"):
        validate_execution_plan(too_many, registry())

    oversized = ExecutionPlan(
        objective_id=objective.id,
        steps=(
            PlanStep(
                step_id="large",
                agent_id="research-agent",
                task_type="research.collect",
                payload={"blob": "x" * 1_000_001},
            ),
        ),
    )
    with pytest.raises(PlanningError, match="1 MB limit"):
        validate_execution_plan(oversized, registry())
