# Worker and outbox runtime

## Task worker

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

## Transactional outbox dispatcher

Task creation writes its `task.accepted` event to the outbox in the same
transaction as the task and audit record. `OutboxDispatcher` provides a
transport-neutral delivery runtime:

- Claims a bounded batch under database leases and commits before network I/O.
- Passes isolated message snapshots to an explicitly configured
  `EventPublisher` adapter.
- Renews each active event lease while the publisher is running.
- Requires the captured lease generation for renewal, success acknowledgement
  and failure recording; stale dispatchers cannot mutate a reclaimed event.
- Records sanitised failures and applies bounded exponential retry backoff.
- Supports a stop-event-controlled polling loop.

An application supplies an `EventPublisher` implementation and runs
`OutboxDispatcher` with a trusted database session factory. No broker,
provider credentials, or external transport is bundled or enabled by default.

Delivery is at-least-once. A publisher can accept an event while the
dispatcher loses its lease or crashes before acknowledgement. Every publisher
must deduplicate by the stable `event_key`; database lease fencing is not an
external fencing token. Do not enable non-idempotent external side effects until
a provider-supported idempotency mechanism or durable action ledger is in place.

## Execution semantics and limits

Task execution is at-least-once in failure scenarios. A worker can perform an
external operation and then lose its lease or crash before recording completion.
A later worker may execute the task again. Therefore:

- Do not register non-idempotent external side effects yet.
- Every future side-effecting handler must use provider-supported idempotency
  keys or a durable action ledger/outbox before it is enabled.
- Task and outbox lease-generation fencing prevents stale workers or dispatchers
  from changing database state after a later claim, even if the same identity is reused.
- This database fence does not fence external services. Provider-level
  idempotency or reconciliation remains necessary for remote operations.
- A worker must not assume that a handler's first execution is its only
  execution.

## Deadline and cancellation limits

Cancellation and deadline enforcement are cooperative. Handlers must periodically
call `context.raise_if_cancelled()` or inspect `context.cancellation_requested`
and return promptly. Python threads cannot safely terminate an uncooperative
handler. The worker can reject late completion and the queue can fail an expired
task, but this does not forcibly stop code already running or reverse external
side effects.

## Security and deployment limits

Worker IDs and dispatcher IDs are currently caller-supplied service labels, not
independently authenticated identities. The API still uses a shared API key and
does not yet provide per-worker RBAC or database roles. Run workers and
dispatchers only in a trusted private environment with restricted database
credentials. Do not expose worker control or database access publicly.

Before enabling real agents or external actions, implement and test:

1. Authenticated worker identities and least-privilege permissions.
2. Provider-level idempotency or a durable action ledger for every external side
   effect; lease-generation fencing only protects database state.
3. A concrete broker/provider adapter and consumer acknowledgement contract.
4. Per-task resource limits, execution timeout policy and bounded shutdown.
5. Independent factual verification and task-type-specific validators.
6. Integration tests for crashes, network partitions, duplicate delivery and
   concurrent external-action attempts.
