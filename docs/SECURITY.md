# Security baseline

## API authentication

All versioned API routes require the configured API_KEY supplied in the X-API-Key header. If no key is configured, protected endpoints fail closed with HTTP 503. The public liveness endpoint exposes no account or application data. This single-key mechanism is an initial service-authentication foundation, not multi-user identity or role-based access control.

## Default-deny action policy

Only explicitly allowlisted public read-only actions are allowed without approval. Restricted external side effects require an approval decision. Unknown actions and prohibited actions are denied.

## Prohibited actions

Agents may not modify security policy, grant permissions, approve their own restricted actions, bypass access controls, export credentials, or access unauthorised data.

## Initial spending posture

Spending is disabled by default. No agent may enable spending or expand its own limits.

## Audit-event integrity

Audit events are written in the same transaction as the objective creation they record. PostgreSQL migration 0003 installs a database trigger that rejects UPDATE and DELETE operations on audit_events. This protects against ordinary application-level mutation, but it is not tamper-proof against database owners/superusers, trigger removal, or privileged schema changes. Production deployment must separate application and migration roles, restrict direct table privileges, and export audit records to independently controlled retention storage.

## Required controls before production

- Per-user/service identity, role-based authorization and ownership checks.
- OAuth 2.0 with least-privilege scopes and encrypted secret storage.
- Approval records bound to an exact action payload and expiry.
- Per-account quotas, rate limits, idempotency keys and replay protection.
- Audit-event retention, privileged-access monitoring and independent backups.
- Emergency stop and account/agent suspension.
- Redaction of credentials and sensitive values from logs.
- Human escalation for CAPTCHA, MFA, login and other access challenges.

The current API-key mechanism and action policy are not a complete production security system.


## Task execution and verification

Task submission persists the task, audit event and outbox dispatch event in one
transaction. Outbox delivery is at-least-once; every consumer must deduplicate
using the immutable event key before causing an external side effect.

Task completion records the worker identifier. The internal verification service
requires a different verifier identifier and stores named checks in
verification_records. PostgreSQL migration 0006 rejects ordinary UPDATE and
DELETE operations on verification records. As with audit events, privileged
database owners can bypass or remove the trigger.

The current verifier identity is not yet backed by distinct authenticated
principals or RBAC. It must remain an internal service primitive until separate
worker/verifier identities and least-privilege permissions are implemented.
Its initial checks are structural; they do not independently establish factual
accuracy or source authenticity.


## Worker credentials and task scopes

- Provision a distinct worker identity through the admin-authenticated `/v1/workers` endpoint. The generated token is returned once; only its SHA-256 hash is stored.
- Give each worker the smallest `allowed_task_types` set and `max_concurrency` required for its role. Worker claims are filtered by that stored scope, not by a worker-supplied claim.
- Inject `OMEGA_WORKER_ID` and `OMEGA_WORKER_TOKEN` through the deployment secret manager. Never put tokens in command-line arguments, source control, task payloads, audit details or logs.
- Worker authentication is checked at claim, execution start, heartbeat and task completion/failure. Revocation stops further claims and causes in-flight work to lose its lease; the task remains recoverable after lease expiry.
- The current admin API key is still a shared administrator credential. Per-human administrator identities and database-level role separation remain future work.

- Rotate a lost or exposed active worker token through `POST /v1/workers/{worker_id}/rotate-token`; the previous token is invalidated immediately. A revoked identity cannot be reactivated.
- Register a separate worker identity per worker process. The stored concurrency limit is enforced per process; it is not a distributed quota across multiple processes sharing one credential.
