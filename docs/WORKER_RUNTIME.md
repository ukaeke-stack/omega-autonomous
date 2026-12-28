# Worker runtime

The worker runtime claims durable tasks from PostgreSQL using bounded leases. Registered handlers execute with cooperative cancellation and deadlines. See the worker CLI and task context APIs in the source package.

## Delivery and execution semantics

Task execution is at-least-once in failure scenarios. A worker can perform an external operation and then lose its lease or crash before recording completion. Lease-generation fencing prevents a stale worker from changing task state after another worker has reclaimed the task, but it cannot undo or fence a remote side effect.

Before enabling real agents or external actions, implement and test:

1. Authenticated worker identities and least-privilege permissions.
2. Provider-level idempotency or a durable action ledger/outbox for every external side effect; lease-generation fencing only protects task-state mutations.
3. A concrete broker adapter and consumer acknowledgement/recovery contract; the current dispatcher is transport-neutral only.
4. Per-task resource limits, execution timeout policy and bounded shutdown.
5. Independent factual verification and task-type-specific validators.
6. Integration tests for worker crashes, network partitions, duplicate delivery and concurrent external-action attempts.

## External action ledger

The durable action ledger records intended external effects before execution and preserves unknown outcomes for reconciliation. It is a safety primitive, not permission to enable arbitrary side-effecting handlers.

## Outbox dispatch runtime

The `OutboxDispatcher` leases a committed batch, passes immutable event envelopes to explicitly registered consumers, and marks an event `published` only after the consumer returns successfully. Consumer exceptions are recorded by exception class only (never raw exception text) and use bounded exponential retry. Events without a registered consumer are terminally failed instead of being silently acknowledged.

Each dispatcher instance uses a process-unique lease-owner token rather than the stable human-readable dispatcher label. This prevents a restarted process with the same configured label from accidentally renewing or acknowledging a lease held by its predecessor. Calls on one instance are serialized to prevent overlapping batches from reclaiming that instance's own expired work.

Consumers must be idempotent by `event_key`. A consumer can commit its work and the dispatcher can crash before recording the acknowledgement; that event will be delivered again after lease recovery. This is at-least-once delivery, not exactly-once. Consumers should keep their deduplication record in the same transaction as their own side effect whenever possible. Keep consumer execution bounded by the configured lease duration; long-running work should be converted into a durable task rather than holding an outbox lease indefinitely.

The dispatcher has no default consumer and intentionally cannot publish to an imaginary broker. Deployments must register concrete consumers in the application process. An empty registry will terminally fail unhandled event types rather than mark them delivered.
