# Engineering Tooling Baseline

This document records the repository's automated engineering checks. A configured workflow is not evidence that a scan passed; inspect the corresponding GitHub Actions run for the exact commit.

## Continuous integration

The CI workflow runs the Ruff linter, applies Alembic migrations against a disposable PostgreSQL service, and executes the pytest suite. Keep database integration tests in CI; do not replace transactional or concurrency guarantees with mocks.

The test step also emits a line-level coverage summary and a Cobertura XML report. GitHub Actions stores the XML report as a short-lived artifact so changes in coverage can be compared across commits. The initial coverage collection is informational: establish a trustworthy baseline before setting a minimum threshold, rather than choosing an arbitrary percentage.

## Security automation

The Security workflow adds three independent checks:

- **pip-audit** checks a frozen list of resolved third-party Python dependencies against published vulnerability advisories. Editable local application code is excluded; runtime and optional development dependencies are installed and their third-party packages are audited.
- **Bandit** performs Python source security analysis over `src/`. Findings require triage; do not suppress rules merely to obtain a green build.
- **GitHub CodeQL** performs semantic static analysis and uploads supported findings to repository code scanning.

Dependabot checks Python dependencies and GitHub Actions updates weekly. Review update diffs and CI results before merging.

## Local commands

Run from the repository root in the project's Python 3.11+ environment:

```bash
python -m pip install -e ".[dev]"
ruff check .
pytest --cov=omega_autonomous --cov-report=term-missing --cov-report=xml:coverage.xml
python -m pip freeze --exclude-editable > /tmp/audit-requirements.txt
pip-audit --requirement /tmp/audit-requirements.txt --strict
bandit -r src -ll -ii
```

## Coverage policy

Coverage is collected at module/line level and uploaded for review. Do not interpret a high aggregate percentage as proof of correctness: preserve focused tests for authorization boundaries, transaction atomicity, idempotency, worker leases, retry behavior, and independent verification. Add a minimum coverage gate only after reviewing the measured baseline and identifying critical modules that need stronger targeted tests.

## Limits and operating rules

- These checks do not prove the application is secure or production-ready.
- Dependency results cover the resolved third-party packages frozen by that workflow run.
- Static analysis does not authorize live penetration tests or testing against third-party systems.
- Never put credentials in workflow files, fixtures, logs, or artifacts.
- Keep GitHub Actions permissions least-privileged. Do not expose write-capable secrets to untrusted pull-request code.
- Treat dependency and static-analysis findings as actionable until reviewed and documented.
- Production observability, backup/restore verification, browser E2E tests, and model/agent evaluation require separate implementation and environment-specific configuration.

## Required checks

Pull requests must pass the repository's required CI and Security status checks on the current pull-request merge commit. Do not bypass branch protection when checks are pending or missing, even if a previous run on the branch head passed.
