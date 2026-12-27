# OMEGA AUTONOMOUS

OMEGA AUTONOMOUS is a cloud-first autonomous AI operating platform. It independently plans, coordinates, executes, verifies and improves authorised work. It is a standalone project, separate from OMEGAPLUS Hybrid and UCENO.

## Operating model

The platform is autonomous by default for routine authorised work: agents plan and delegate tasks, use registered tools, recover from failures, verify results and optimise workflows without repeated human approval.

A dedicated **Autonomous Evolution Engine** is a foundational capability. It observes performance, diagnoses weaknesses, designs changes, programmes and tests candidates in isolated environments, evaluates them against baselines, and retains evidence-supported improvements with rollback capability.

Autonomy is governed by independent policy enforcement. Agents cannot change security policy, grant themselves permissions, approve their own restricted actions, bypass authentication/access controls, expose secrets or authorise financial spending. Financial transactions and paid resources require explicit user authorisation.

## Current status

Phase 1 foundation is under development. The current pull request adds PostgreSQL persistence for objectives and audit events, API-key authentication, database migrations, and PostgreSQL-backed CI. Durable task execution, independent verification, the orchestrator and evolution engine are subsequent implementation work. Do not treat the platform as production-ready until its database migrations, tests and security gates pass.

## Local development

1. Create and activate a Python 3.11+ virtual environment.
2. Install development dependencies with: `pip install -e ".[dev]"`
3. Copy `.env.example` to `.env` and configure `DATABASE_URL` and `API_KEY`.
4. Apply database migrations with: `alembic upgrade head`
5. Start the API with: `uvicorn omega_autonomous.main:app --reload`
6. Run tests with: `pytest`

The database migration must be applied before objective endpoints are used. The health liveness endpoint is intentionally public. All `/v1` endpoints require the `X-API-Key` header.

## Architecture documents

- [Delivery roadmap](docs/ROADMAP.md)
- [Autonomy and Evolution Engine](docs/AUTONOMY_AND_EVOLUTION.md)
- [Security baseline](docs/SECURITY.md)

