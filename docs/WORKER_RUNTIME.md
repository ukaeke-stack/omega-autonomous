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
consumer acknowledgement integration are not yet implemented. Outbox dispatcher leases use monotonically increasing generations; every renewal, publish acknowledgement, and failure transition must present the generation captured at claim time. This fences stale executions even when a dispatcher identity is reused. Delivery remains at-least-once, so consumers must deduplicate with the stable `event_key`.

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


## Outbox dispatch runtime

The `OutboxDispatcher` leases a committed batch, passes immutable event envelopes to explicitly registered consumers, and marks an event `published` only after the consumer returns successfully. Consumer exceptions are recorded by exception class only (never raw exception text) and use bounded exponential retry. Events without a registered consumer are terminally failed instead of being silently acknowledged.

Each dispatcher instance uses a process-unique lease-owner token rather than the stable human-readable dispatcher label. This prevents a restarted process with the same configured label from accidentally renewing or acknowledging a lease held by its predecessor. Calls on one instance are serialized to prevent overlapping batches from reclaiming that instance's own expired work.

Consumers must be idempotent by `event_key`. A consumer can commit its work and the dispatcher can crash before recording the acknowledgement; that event will be delivered again after lease recovery. This is at-least-once delivery, not exactly-once. Consumers should keep their deduplication record in the same transaction as their own side effect whenever possible. Keep consumer execution bounded by the configured lease duration; long-running work should be converted into a durable task rather than holding an outbox lease indefinitely.

The dispatcher has no default consumer and intentionally cannot publish to an imaginary broker. Deployments must register concrete consumers in the application process. An empty registry will terminally fail unhandled event types rather than mark them delivered.


## Authenticated worker setup

1. An administrator creates a worker with `POST /v1/workers`, supplying a unique lowercase `worker_id`, explicit `allowed_task_types`, and `max_concurrency` (1-32). The response contains a random token exactly once.
2. Store the token in the deployment secret manager and inject it as `OMEGA_WORKER_TOKEN`; inject the matching ID as `OMEGA_WORKER_ID`. Do not pass the token on the command line.
3. Start the worker with the usual concurrency and lease settings. Startup claims are rejected if the credential is unknown, incorrect or revoked, or if configured concurrency exceeds the registered cap.
4. Revoke with `POST /v1/workers/{worker_id}/revoke`. The worker checks its identity during heartbeats and before state mutations. In-flight handlers must cooperate with cancellation; revoked work is not force-killed and its lease is recovered after expiry.

A worker can only claim the task types stored on its identity. A handler must also be explicitly registered in that worker process. The intersection of both allowlists determines executable task types.

Token rotation: call `POST /v1/workers/{worker_id}/rotate-token`, then update the deployment secret with the newly returned token. The previous token is invalid immediately. Provision a separate worker identity for each process; the concurrency limit is per process.
