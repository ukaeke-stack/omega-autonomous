# OMEGA AUTONOMOUS

OMEGA AUTONOMOUS is a cloud-first autonomous AI operating platform. It independently plans, coordinates, executes, verifies and improves authorised work. It is a standalone project, separate from OMEGAPLUS Hybrid and UCENO.

## Operating model

The platform is autonomous by default for routine authorised work: agents plan and delegate tasks, use registered tools, recover from failures, verify results and optimise workflows without repeated human approval.

A dedicated **Autonomous Evolution Engine** is a foundational capability. It observes performance, diagnoses weaknesses, designs changes, programmes and tests candidates in isolated environments, evaluates them against baselines, and retains evidence-supported improvements with rollback capability.

Autonomy is governed by independent policy enforcement. Agents cannot change security policy, grant themselves permissions, approve their own restricted actions, bypass authentication/access controls, expose secrets or authorise financial spending. Financial transactions and paid resources require explicit user authorisation.

## Current status

Phase 1 infrastructure has been merged to `main`: PostgreSQL persistence, API-key authentication, durable task records, leased task execution primitives, a transactional outbox, idempotent task submission, cancellation and PostgreSQL-backed CI. Phase 2 now includes an initial PostgreSQL worker runtime and structural independent verification. The worker executes only explicitly registered handlers; the default handler is a diagnostic smoke test, not an AI agent. An initial validated planning service and dependency-gated task graph are now implemented. LLM-backed planning, operational specialist agents, production outbox consumers and the evolution engine remain subsequent implementation work. Do not treat the platform as production-ready until its database migrations, tests and security gates pass.

## Local development

1. Create and activate a Python 3.11+ virtual environment.
2. Install development dependencies with: `pip install -e ".[dev]"`
3. Copy `.env.example` to `.env` and configure `DATABASE_URL` and `API_KEY`.
4. Apply database migrations with: `alembic upgrade head`
5. Start the API with: `uvicorn omega_autonomous.main:app --reload`
6. Run tests with: `pytest`

The database migration must be applied before objective or task endpoints are used. The health liveness endpoint is intentionally public. All `/v1` endpoints require the `X-API-Key` header. Task submission accepts an optional `Idempotency-Key` header and writes the task, audit event and outbox event in one transaction.

## Architecture documents

- [Delivery roadmap](docs/ROADMAP.md)
- [Autonomy and Evolution Engine](docs/AUTONOMY_AND_EVOLUTION.md)
- [Security baseline](docs/SECURITY.md)
- [Independent verification contract](docs/VERIFICATION.md)
- [Worker runtime and execution limits](docs/WORKER_RUNTIME.md)
- [Orchestrator and dependency-gated execution](docs/ORCHESTRATOR.md)


## Durable task execution

The Phase 1 task foundation persists task payloads, idempotency keys, attempt
limits, deadlines, worker leases and lifecycle state in PostgreSQL. The task
queue service supports concurrent PostgreSQL claiming with row locks and
`SKIP LOCKED`, lease renewal, expired-lease recovery, bounded exponential
backoff, and completion/failure recording.

Queue operations deliberately do not commit: the worker owns the transaction,
so task changes and append-only audit events can be committed atomically. A
worker-reported completion is recorded as `completed`; only a separate
independent verifier may later mark it `verified`.

The current task API supports idempotent submission, status retrieval and cancellation. The outbox persists dispatch events atomically with task creation and provides leased claiming, retries and delivery acknowledgement. Outbox delivery is at-least-once: dispatch consumers must deduplicate using `event_key`. The initial worker runtime is implemented and documented in [Worker Runtime](docs/WORKER_RUNTIME.md). It polls PostgreSQL directly and currently runs only explicitly registered handlers; the default handler is diagnostic-only. An outbox dispatcher, external broker integration, authenticated worker identities, fencing/idempotency for external actions, real specialist agents and domain-specific factual validators remain outstanding.


## Read-only browser observation

OMEGA can delegate public-page observation to the separately deployed [Obscura browser engine](https://github.com/h4ckf0r0day/obscura). The `obscura.observe` worker task uses authenticated CDP, rejects local/private URL targets, enforces navigation and output limits, and returns bounded page text only. It does not automate logins, click controls, submit forms, or execute caller-supplied scripts. See [Obscura integration and deployment](docs/OBSCURA_INTEGRATION.md) for the private-service setup and required environment variables.
