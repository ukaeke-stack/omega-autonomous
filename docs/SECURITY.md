# Security baseline

## Default-deny action policy

Only explicitly allowlisted public read-only actions are allowed without approval. Restricted external side effects require an approval decision. Unknown actions and prohibited actions are denied.

## Prohibited actions

Agents may not modify security policy, grant permissions, approve their own restricted actions, bypass access controls, export credentials, or access unauthorised data.

## Initial spending posture

Spending is disabled by default. No agent may enable spending or expand its own limits.

## Required controls before production

- OAuth 2.0 with least-privilege scopes and encrypted secret storage.
- Authenticated users and service identities with explicit ownership checks.
- Approval records bound to an exact action payload and expiry.
- Per-account quotas, rate limits, idempotency keys and replay protection.
- Append-only audit events for decisions and external actions.
- Emergency stop and account/agent suspension.
- Redaction of credentials and sensitive values from logs.
- Human escalation for CAPTCHA, MFA, login and other access challenges.

The initial API scaffold is not production-ready and does not yet implement these controls.
