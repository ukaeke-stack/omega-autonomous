# Orchestrator and dependency-gated execution

## Implemented foundation

The orchestration service now has an `Orchestrator` coordinator and an
`ObjectivePlanner` protocol. The coordinator loads an objective, asks the
planner to build a structured plan without holding a database transaction open,
validates the returned objective identity, then atomically persists the graph.
The current planning contract remains model-independent: a caller supplies an
`ExecutionPlan`; the service validates
it against an explicit `AgentRegistry`, checks that every task type is
authorised for its selected agent, rejects malformed JSON payloads, validates
all dependency references, rejects cycles, and applies a 100-step plan limit and 1 MB per-step JSON payload limit before persistence.

Accepted plans are persisted transactionally as:

- An `ObjectivePlanRecord` snapshot containing the validated plan and task-ID
  mapping.
- Durable task rows associated with the objective.
- Directed prerequisite edges in `task_dependencies`.
- A `task.planned` outbox event per task and one `objective.plan_accepted` event; planned events do not imply that blocked tasks are ready to execute.
- Audit events for plan acceptance and every planned task.

The first version deliberately supports one plan per objective. Replanning is
rejected until a safe cancellation/reconciliation lifecycle exists; silently
creating a second graph would leave the first graph executable.

## Execution gate

The task queue enforces dependency state independently of the planner:

- Tasks with no prerequisites may be claimed normally.
- A dependent task is not claimable until every prerequisite is in the
  independently verified `verified` state.
- A worker-reported `completed` state does not unlock downstream work.
- If a prerequisite becomes `failed` or `cancelled`, all downstream tasks
  are failed with `dependency_failed`; propagation continues through the
  dependency graph.

The gate is applied inside the queue claim transaction, so a worker cannot
bypass it by submitting its own task payload or claiming a dependent task
directly.

## Current limits

This is not yet a complete autonomous orchestrator:

- There is no LLM-backed objective decomposition or planning provider.
- There are no production Research, Social Media or Communication agents.
- Agent definitions are currently in-process registrations, not a persisted
  agent catalogue or admin-managed registry.
- The API does not yet expose plan submission because no operational agent
  capability set is ready to advertise.
- Worker handler registration remains separate; a plan using an unregistered
  worker handler will fail rather than execute.
- Per-agent concurrency, budgets, model routing and tool permissions are not
  yet enforced by a scheduler.

Do not register a capability as operational until its worker handler, policy
permissions, result schema and independent verification contract exist.

## Next work

1. Define an objective-planner interface and a no-cost deterministic test
   planner; add model-provider adapters only after credentials and spending
   controls are configured.
2. Persist agent definitions, capability versions, health and execution limits.
3. Build agent execution contexts with tool allowlists and independent policy
   enforcement.
4. Add result schemas and task-type-specific verification before downstream
   tasks can be released.
5. Add plan lifecycle reconciliation, cancellation propagation and safe replan.
6. Expose objective plan submission and inspection APIs only after operational
   agent handlers are available.
