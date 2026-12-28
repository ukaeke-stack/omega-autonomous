"""Validated objective planning and durable task-graph persistence."""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from omega_autonomous.dependency_models import (
    ObjectivePlanRecord,
    TaskDependencyRecord,
)
from omega_autonomous.models import (
    AuditEventRecord,
    ObjectiveRecord,
    OutboxEventRecord,
    TaskRecord,
)

_STEP_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_TASK_TYPE = re.compile(r"^[a-z][a-z0-9_.-]{0,99}$")


class PlanningError(ValueError):
    """Raised when an execution plan is invalid or cannot be persisted."""


@dataclass(frozen=True)
class AgentDefinition:
    agent_id: str
    task_types: frozenset[str]
    enabled: bool = True
    version: int = 1
    max_concurrency: int = 1
    max_attempts: int = 3


class AgentRegistry:
    """Explicit capability registry; planners cannot invent agent capabilities."""

    def __init__(self, agents: tuple[AgentDefinition, ...] = ()) -> None:
        self._agents: dict[str, AgentDefinition] = {}
        for agent in agents:
            self.register(agent)

    def register(self, agent: AgentDefinition) -> None:
        if not isinstance(agent.agent_id, str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]{0,63}", agent.agent_id
        ):
            raise PlanningError("agent_id must be a lowercase stable identifier")
        if agent.agent_id in self._agents:
            raise PlanningError(f"Agent '{agent.agent_id}' is already registered")
        if (
            not isinstance(agent.task_types, (set, frozenset, tuple, list))
            or not agent.task_types
            or any(
                not isinstance(item, str) or not _TASK_TYPE.fullmatch(item)
                for item in agent.task_types
            )
        ):
            raise PlanningError("Agents must declare one or more valid task types")
        if not isinstance(agent.enabled, bool):
            raise PlanningError("Agent enabled flag must be boolean")
        if (
            isinstance(agent.version, bool)
            or not isinstance(agent.version, int)
            or agent.version < 1
        ):
            raise PlanningError("Agent version must be a positive integer")
        if (
            isinstance(agent.max_concurrency, bool)
            or not isinstance(agent.max_concurrency, int)
            or not 1 <= agent.max_concurrency <= 32
        ):
            raise PlanningError("Agent max_concurrency must be between 1 and 32")
        if (
            isinstance(agent.max_attempts, bool)
            or not isinstance(agent.max_attempts, int)
            or not 1 <= agent.max_attempts <= 10
        ):
            raise PlanningError("Agent max_attempts must be between 1 and 10")
        self._agents[agent.agent_id] = agent

    def get(self, agent_id: str) -> AgentDefinition | None:
        return self._agents.get(agent_id)

    def enabled_agents(self) -> tuple[AgentDefinition, ...]:
        return tuple(
            self._agents[key] for key in sorted(self._agents) if self._agents[key].enabled
        )


@dataclass(frozen=True)
class PlanStep:
    step_id: str
    agent_id: str
    task_type: str
    payload: dict
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutionPlan:
    objective_id: UUID
    steps: tuple[PlanStep, ...]
    planner_id: str = "orchestrator"


def validate_execution_plan(plan: ExecutionPlan, registry: AgentRegistry) -> tuple[str, ...]:
    if not isinstance(plan.objective_id, UUID):
        raise PlanningError("objective_id must be a UUID")
    if not isinstance(plan.steps, (tuple, list)) or not plan.steps:
        raise PlanningError("An execution plan must contain at least one step")
    if len(plan.steps) > 100:
        raise PlanningError("An execution plan cannot contain more than 100 steps")
    if (
        not isinstance(plan.planner_id, str)
        or not plan.planner_id
        or len(plan.planner_id) > 200
        or plan.planner_id.strip() != plan.planner_id
    ):
        raise PlanningError("planner_id must contain 1-200 non-whitespace-padded characters")

    by_id: dict[str, PlanStep] = {}
    for step in plan.steps:
        if not isinstance(step, PlanStep):
            raise PlanningError("Every plan step must be a PlanStep")
        if not isinstance(step.step_id, str) or not _STEP_ID.fullmatch(step.step_id):
            raise PlanningError(f"Invalid step_id '{step.step_id}'")
        if step.step_id in by_id:
            raise PlanningError(f"Duplicate step_id '{step.step_id}'")
        if not isinstance(step.task_type, str) or not _TASK_TYPE.fullmatch(step.task_type):
            raise PlanningError(f"Invalid task_type for step '{step.step_id}'")
        if not isinstance(step.agent_id, str):
            raise PlanningError(f"Invalid agent_id for step '{step.step_id}'")
        agent = registry.get(step.agent_id)
        if agent is None or not agent.enabled:
            raise PlanningError(f"Agent '{step.agent_id}' is not registered and enabled")
        if step.task_type not in agent.task_types:
            raise PlanningError(
                f"Agent '{step.agent_id}' is not authorised for task type '{step.task_type}'"
            )
        if not isinstance(step.payload, dict):
            raise PlanningError(f"Payload for step '{step.step_id}' must be an object")
        try:
            encoded_payload = json.dumps(step.payload, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise PlanningError(f"Payload for step '{step.step_id}' is not valid JSON") from exc
        if len(encoded_payload.encode("utf-8")) > 1_000_000:
            raise PlanningError(f"Payload for step '{step.step_id}' exceeds the 1 MB limit")
        if not isinstance(step.depends_on, (tuple, list)) or any(
            not isinstance(item, str) for item in step.depends_on
        ):
            raise PlanningError(f"Dependencies for step '{step.step_id}' must be step IDs")
        if len(set(step.depends_on)) != len(step.depends_on):
            raise PlanningError(f"Step '{step.step_id}' contains duplicate dependencies")
        by_id[step.step_id] = step

    indegree = {step_id: 0 for step_id in by_id}
    dependents: dict[str, list[str]] = defaultdict(list)
    for step in plan.steps:
        for prerequisite in step.depends_on:
            if prerequisite not in by_id:
                raise PlanningError(
                    f"Step '{step.step_id}' depends on unknown step '{prerequisite}'"
                )
            if prerequisite == step.step_id:
                raise PlanningError(f"Step '{step.step_id}' cannot depend on itself")
            indegree[step.step_id] += 1
            dependents[prerequisite].append(step.step_id)

    ready = deque(step_id for step_id in by_id if indegree[step_id] == 0)
    order: list[str] = []
    while ready:
        current = ready.popleft()
        order.append(current)
        for dependent in dependents[current]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                ready.append(dependent)
    if len(order) != len(by_id):
        raise PlanningError("Execution plan contains a dependency cycle")
    return tuple(order)


def persist_execution_plan(
    session: Session,
    plan: ExecutionPlan,
    registry: AgentRegistry,
    *,
    now: datetime | None = None,
) -> ObjectivePlanRecord:
    """Persist the plan, task graph, audit trail and dispatch events atomically.

    The caller owns the transaction. Downstream tasks remain accepted but cannot
    be claimed until every prerequisite reaches the independently verified state.
    """
    order = validate_execution_plan(plan, registry)
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise PlanningError("Plan timestamps must be timezone-aware")
    objective = session.scalar(
        select(ObjectiveRecord).where(ObjectiveRecord.id == plan.objective_id).with_for_update()
    )
    if objective is None:
        raise PlanningError("Objective does not exist")

    existing = session.scalar(
        select(ObjectivePlanRecord.id).where(
            ObjectivePlanRecord.objective_id == plan.objective_id
        )
    )
    if existing is not None:
        raise PlanningError(
            "Objective already has a persisted plan; plan replacement is not yet supported"
        )
    revision = 1
    step_by_id = {step.step_id: step for step in plan.steps}
    task_ids = {step_id: uuid4() for step_id in order}
    plan_payload = {
        "steps": [
            {
                "step_id": step.step_id,
                "task_id": str(task_ids[step.step_id]),
                "agent_id": step.agent_id,
                "task_type": step.task_type,
                "payload": step.payload,
                "depends_on": list(step.depends_on),
            }
            for step in plan.steps
        ]
    }
    record = ObjectivePlanRecord(
        objective_id=objective.id,
        revision=revision,
        planner_id=plan.planner_id,
        status="accepted",
        plan=plan_payload,
        created_at=current,
    )
    session.add(record)

    for step_id in order:
        step = step_by_id[step_id]
        task_id = task_ids[step_id]
        session.add(
            TaskRecord(
                id=task_id,
                objective_id=objective.id,
                task_type=step.task_type,
                payload=step.payload,
                created_by=f"agent:{step.agent_id}",
                status="accepted",
            )
        )
        for prerequisite in step.depends_on:
            session.add(
                TaskDependencyRecord(
                    dependent_task_id=task_id,
                    prerequisite_task_id=task_ids[prerequisite],
                )
            )
        session.add(
            OutboxEventRecord(
                event_key=f"task.planned:{task_id}",
                event_type="task.planned",
                aggregate_type="task",
                aggregate_id=str(task_id),
                payload={
                    "task_id": str(task_id),
                    "task_type": step.task_type,
                    "objective_id": str(objective.id),
                    "plan_revision": revision,
                },
                status="pending",
            )
        )
        session.add(
            AuditEventRecord(
                event_type="task.planned",
                actor=f"agent:{step.agent_id}",
                resource_type="task",
                resource_id=str(task_id),
                details={
                    "objective_id": str(objective.id),
                    "plan_revision": revision,
                    "step_id": step_id,
                    "depends_on": list(step.depends_on),
                },
            )
        )

    objective.status = "planned"
    session.add(
        AuditEventRecord(
            event_type="objective.plan_accepted",
            actor=f"planner:{plan.planner_id}",
            resource_type="objective",
            resource_id=str(objective.id),
            details={
                "plan_revision": revision,
                "step_count": len(plan.steps),
                "step_order": list(order),
            },
        )
    )
    session.add(
        OutboxEventRecord(
            event_key=f"objective.plan_accepted:{objective.id}:{revision}",
            event_type="objective.plan_accepted",
            aggregate_type="objective",
            aggregate_id=str(objective.id),
            payload={
                "objective_id": str(objective.id),
                "plan_revision": revision,
                "step_count": len(plan.steps),
            },
            status="pending",
        )
    )
    session.flush()
    return record



class ObjectivePlanner(Protocol):
    """Pure planning adapter; model calls must not persist or execute side effects."""

    def build_plan(
        self, objective: ObjectiveRecord, registry: AgentRegistry
    ) -> ExecutionPlan: ...


@dataclass(frozen=True)
class PlanOutcome:
    objective_id: UUID
    plan_id: UUID
    revision: int
    step_count: int


class Orchestrator:
    """Coordinate planning and atomically persist a validated execution graph."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        planner: ObjectivePlanner,
        registry: AgentRegistry,
    ) -> None:
        self.session_factory = session_factory
        self.planner = planner
        self.registry = registry

    def plan_objective(self, objective_id: UUID) -> PlanOutcome:
        # Do not hold a database transaction open while a planner/model works.
        with self.session_factory() as session:
            objective = session.get(ObjectiveRecord, objective_id)
            if objective is None:
                raise PlanningError("Objective does not exist")

        plan = self.planner.build_plan(objective, self.registry)
        if not isinstance(plan, ExecutionPlan) or plan.objective_id != objective_id:
            raise PlanningError("Planner returned a plan for a different objective")

        with self.session_factory() as session:
            record = persist_execution_plan(session, plan, self.registry)
            session.commit()
            return PlanOutcome(
                objective_id=objective_id,
                plan_id=record.id,
                revision=record.revision,
                step_count=len(plan.steps),
            )
