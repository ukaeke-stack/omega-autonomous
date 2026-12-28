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
outbox is persisted with task creation. A transport-neutral dispatcher is
implemented, but no broker adapter or consumer acknowledgement integration is
configured by default.

Task execution is at-least-once in failure scenarios. A worker can perform an
external operation and then lose its lease or crash before recording completion.
A later worker may execute the task again. Therefore:

- Do not register non-idempotent external side effects yet.
- Every future side-effecting handler must use provider-supported idempotency
  keys or a durable action ledger/outbox before it is enabled.
- Lease-generation fencing prevents stale workers from renewing or changing task state after a later claim, even if the same worker ID is reused.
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
3. A concrete broker adapter and consumer acknowledgement/recovery contract; the current dispatcher is transport-neutral only.
4. Per-task resource limits, execution timeout policy and bounded shutdown.
5. Independent factual verification and task-type-specific validators.
6. Integration tests for worker crashes, network partitions, duplicate
delivery and concurrent external-action attempts.


## External action ledger

Side-effecting handlers must prepare an `ActionRecord` before calling an external
provider. The ledger binds a task-local action key to a canonical payload hash,
provider identity, the JSON request payload and optional provider idempotency key. Never store credentials or secrets in action payloads; use secret references resolved only at execution. Reusing the same
(task, action key) with a different provider, payload or provider key is rejected.

The action lifecycle is `prepared -> executing -> completed|failed`. Beginning
and acknowledging an action require the worker's current task lease generation.
A definitive provider rejection may be recorded as `failed`. If the task lease
ends while an action is still executing, recovery changes it to `unknown`;
unknown actions are deliberately not retried automatically because the remote
operation may already have succeeded.

A handler must pass the persisted provider idempotency key to a provider that
documents support for it. The ledger alone cannot guarantee exactly-once remote
effects, and a local timeout cannot prove that the provider did not complete the
operation. Unknown outcomes require provider-side lookup or human reconciliation
before any retry. The action ledger is a safety primitive, not permission to
enable arbitrary side-effecting handlers.


## Outbox dispatcher

`OutboxDispatcher` claims bounded batches from the transactional outbox, commits
its lease before publisher I/O, and passes immutable event snapshots to an
explicitly injected `EventPublisher`. Successful delivery is acknowledged only
while the lease is still valid. Publisher failures are persisted as sanitized
exception-class diagnostics and use bounded retry backoff.

Delivery is at-least-once. A publish may succeed remotely while its local
acknowledgement is lost, so every publisher and consumer must deduplicate using
the stable `event_key`. Each dispatcher process uses a unique lease-owner token,
and calls on one dispatcher instance are serialized to prevent an overlapping
batch from reclaiming its own in-flight lease. These controls do not replace
provider-side idempotency or the durable action ledger for external side effects.

The dispatcher has no broker/provider adapter, credentials, or side-effecting
transport configured by default. `run_forever` polls until its cooperative stop
event is set; an unresponsive publisher can delay shutdown because transport
timeouts remain the adapter's responsibility.
