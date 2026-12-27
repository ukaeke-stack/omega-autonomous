# OMEGA AUTONOMOUS

OMEGA AUTONOMOUS is a cloud-first platform for coordinating bounded, auditable AI agents. It is a standalone project and is not part of OMEGAPLUS Hybrid or UCENO.

## Current status

Phase 1 foundation is being established. This initial scaffold provides an API health surface, objective intake, a deny-by-default action policy, container packaging, and CI checks. The in-memory objective store is development-only; PostgreSQL-backed persistence and durable workflow execution are required before multi-worker or production use.

## Local development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
uvicorn omega_autonomous.main:app --reload
pytest
```

Copy `.env.example` to `.env` and configure values as needed.

## Safety baseline

- Unknown actions are denied.
- Prohibited actions are always denied.
- Restricted external side effects require an approval decision.
- Spending is disabled by default.
- Authentication challenges and access controls must never be bypassed.

See [Security](docs/SECURITY.md) and [Roadmap](docs/ROADMAP.md).
