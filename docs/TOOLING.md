# Engineering Tooling Baseline

This document records the repository's automated engineering checks. A configured workflow is not evidence that a scan passed; inspect the corresponding GitHub Actions run for the exact commit.

## Continuous integration

The existing CI workflow runs the Ruff linter, applies Alembic migrations against a disposable PostgreSQL service, and executes the pytest suite. Keep database integration tests in CI; do not replace them with mocks when they cover transactional or concurrency guarantees.

## Security automation

The Security workflow adds three independent checks:

- **pip-audit** checks a frozen list of resolved third-party Python dependencies against published vulnerability advisories. Editable local application code is excluded from the dependency list; both runtime and optional development dependencies are installed and their resolved third-party packages are audited.
- **Bandit** performs Python source security analysis over `src/`. Findings need triage; do not suppress rules merely to obtain a green build.
- **GitHub CodeQL** performs semantic static analysis and uploads supported findings to repository code scanning.

Dependabot checks Python dependencies and GitHub Actions updates weekly. Review update diffs and CI results before merging.

## Local commands

Run from the repository root in the project's Python 3.11+ environment:

```bash
python -m pip install -e .
python -m pip install "ruff>=0.6,<1" "pytest>=8.3,<9" "pip-audit>=2.7,<3" "bandit>=1.8,<2"
ruff check .
pytest
python -m pip freeze --exclude-editable > /tmp/audit-requirements.txt
pip-audit --requirement /tmp/audit-requirements.txt --strict
bandit -r src -ll -ii
```

## Limits and operating rules

- These checks do not prove the application is secure or production-ready.
- Dependency results cover the resolved third-party packages frozen by that workflow run.
- Scans run against repository code and dependency metadata; they do not authorize live penetration tests or tests against third-party systems.
- Never put credentials in workflow files, fixtures, logs, or artifacts.
- Keep GitHub Actions permissions least-privileged. Do not expose write-capable secrets to untrusted pull-request code.
- Treat dependency and static-analysis findings as actionable until reviewed and documented.
- Production observability, backup/restore verification, browser E2E tests, and model/agent evaluation require separate implementation and environment-specific configuration.


## Required checks

Pull requests must pass the repository's required CI and Security status checks
on the current pull-request merge commit. Do not bypass branch protection when
checks are pending or missing, even if a previous run on the branch head passed.
