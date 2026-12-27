# Independent verification

## Purpose

Worker-reported completion is not verified completion. A task moves from
`executing` to `completed` when its assigned worker submits a result. A
separate verifier evaluates the result and records an immutable verification
record before the task can move to `verified`.

## Current structural verifier

The initial verifier checks:

- The result is a JSON object.
- A non-empty summary is present.
- The result does not report an error.
- Optional task-declared required output keys are present.
- If evidence is required or supplied, each evidence item contains a non-empty
  source, timezone-aware ISO 8601 observation timestamp and HTTP(S) URL.
- The verifier identity differs from the worker identity recorded at completion.

The task transition, verification record and audit event are written in the
caller's single SQLAlchemy transaction. The verification record is protected
against ordinary PostgreSQL UPDATE and DELETE operations by a database trigger.

## Important limitation

These checks validate result structure and basic consistency. They do not
independently establish that a cited webpage is authentic, that a claim follows
from its source, that data is current, or that a calculation is correct.
Domain-specific validators must be added for research, data, communications,
software engineering and other task types. Those validators should fetch or
recompute evidence independently rather than trusting worker-supplied claims.

A passing structural verification must not be marketed as a factual guarantee.

## Extension contract

Future task-type validators should:

1. Be registered independently from the worker implementation.
2. Declare required result fields and evidence requirements.
3. Fetch or recompute critical facts independently where possible.
4. Return named checks with pass/fail outcomes and concise evidence.
5. Fail closed when required evidence or validator capabilities are missing.
6. Preserve validator version, provenance and verification time in the
   verification record.
7. Never allow the task worker to approve its own result.

The current service stores named checks and verifier identity. Validator version
and richer provenance fields are planned for a later migration.


## Identity and trust boundary

The current service compares the recorded `completed_by` worker identifier with
the supplied `verifier_id` and rejects matching values. These identifiers are
not yet backed by separate authenticated principals: Phase 1 currently uses a
single shared API key, and worker/verifier service credentials and RBAC are not
implemented. Therefore this check is a lifecycle guard, not a cryptographic or
administrative separation guarantee. Keep the verifier internal until distinct
service identities and least-privilege database/API permissions are deployed.
