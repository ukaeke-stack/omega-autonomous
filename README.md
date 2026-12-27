# OMEGA AUTONOMOUS

OMEGA AUTONOMOUS is a cloud-first platform for coordinating bounded, auditable AI agents. It is a standalone project and is not part of OMEGAPLUS Hybrid or UCENO.

## Current status

The Phase 1 foundation includes a FastAPI API, API-key protection for application endpoints, PostgreSQL persistence models and an Alembic migration, a deny-by-default action policy, container packaging, and CI checks.

## Local development

1. Create and activate a Python 3.11+ virtual environment.
2. Install development dependencies with: pip install -e ".[dev]"
3. Copy .env.example to .env and configure DATABASE_URL and API_KEY.
4. Apply database migrations with: alembic upgrade head
5. Start the API with: uvicorn omega_autonomous.main:app --reload
6. Run tests with: pytest

The database migration must be applied before objective endpoints are used. The health liveness endpoint is intentionally public. All /v1 endpoints require the X-API-Key header.

## Safety baseline

- Unknown actions are denied.
- Prohibited actions are always denied.
- Restricted external side effects require a separate approval workflow, which is not yet implemented.
- Spending is disabled by default.
- Authentication challenges and access controls must never be bypassed.

See docs/SECURITY.md and docs/ROADMAP.md.
