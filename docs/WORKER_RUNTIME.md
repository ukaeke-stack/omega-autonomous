# Worker runtime

## What is implemented

The `omega-worker` process polls the PostgreSQL task table, claims a bounded
number of tasks under leases, and executes only handlers explicitly registered
in its local `TaskHandlerRegistry`. It supports:

- Configurable worker identity, concurrency, poll interval and lease duration.
- A heartbeat thread that renews leases while a handler is active.
- Recovery when a lease expires, with bounded attempts and queue backoff.
- Monotonically increasing lease-generation fencing on every claim; queue mutations require the generation captured by the claiming worker.
- Cooperative cancellation through `TaskContext`.
- Cooperative deadline notification through `TaskContext.raise_if_cancelled()`.
- Terminal handling for unknown task types and non-retryable failures.
- Sanitised exception metadata: raw exception messages are not persisted.
- Graceful polling stop on SIGINT/SIGTERM; active handlers are allowed to finish.

Run locally after applying database migrations and configuring the environment:

```bash
omega-worker --worker-id local-worker --concurrency 2 --poll-interval 1 --lease-seconds 60
```

The default registry contains only `diagnostic.echo`, a non-side-effecting smoke
test handler. It is not an AI agent, model integration, browser controller or
production task capability. Application-specific handlers must be explicitly
registered in code.

## Delivery and execution semantics

The worker currently claims tasks directly from PostgreSQL. The transactional
outbox is persisted with task creation, but an outbox-to-broker dispatcher and
consumer acknowledgement integration are not yet implemented. Outbox dispatcher
leases also use monotonically increasing generations; renew, publish acknowledgement
and failure recording must present the generation captured at claim time. This
prevents a reclaimed event from being mutated by an earlier execution, including
when a dispatcher reuses the same worker ID. Delivery remains at-least-once: the
consumer must deduplicate using the stable `event_key`.

Task execution is at-least-once in failure scenarios. A worker can perform an
external operation and then lose its lease or crash before recording completion.
A later worker may execute the task again. Therefore:

- Do not register non-idempotent external side effects yet.
- Every future side-effecting handler must use provider-supported idempotency
  keys or a durable action ledger/outbox before it is enabled.
- Task and outbox lease-generation fencing prevents stale workers or dispatchers from renewing or changing database state after a later claim, even if the same identity is reused.
- This database fence does not fence external services. Every future side-effecting handler must also use provider-supported idempotency keys or a durable action ledger/outbox; lease fencing alone cannot prevent duplicate remote operations.
- A worker must not assume that a handler's first execution is its only execution.

## Deadline and cancellation limits

Cancellation and deadline enforcement are cooperative. Handlers must periodically
call `context.raise_if_cancelled()` or inspect `context.cancellation_requested`
and return promptly. Python threads cannot safely terminate an uncooperative
handler. The worker can reject late completion and the queue can fail an expired
task, but this does not forcibly stop code already running or reverse external
side effects.

## Security and deployment limits

Worker IDs are currently caller-supplied service labels, not independently
authenticated identities. The API still uses a shared API key and does not yet
provide per-worker RBAC or database roles. The worker must run only in a trusted
private environment with restricted database credentials. Do not expose worker
control or database access publicly.

Before enabling real agents or external actions, implement and test:

1. Authenticated worker identities and least-privilege permissions.
2. Provider-level idempotency or a durable action ledger/outbox for every external side effect; lease-generation fencing only protects task-state mutations.
3. Outbox dispatcher and delivery acknowledgement/recovery.
4. Per-task resource limits, execution timeout policy and bounded shutdown.
5. Independent factual verification and task-type-specific validators.
6. Integration tests for worker crashes, network partitions, duplicate
   delivery and concurrent external-action attempts.
