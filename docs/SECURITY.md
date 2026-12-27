# Security baseline

## API authentication

All versioned API routes require the configured API_KEY supplied in the X-API-Key header. If no key is configured, protected endpoints fail closed with HTTP 503. The public liveness endpoint exposes no account or application data. This single-key mechanism is an initial service-authentication foundation, not multi-user identity or role-based access control.

## Default-deny action policy

Only explicitly allowlisted public read-only actions are allowed without approval. Restricted external side effects require an approval decision. Unknown actions and prohibited actions are denied.

## Prohibited actions

Agents may not modify security policy, grant permissions, approve their own restricted actions, bypass access controls, export credentials, or access unauthorised data.

## Initial spending posture

Spending is disabled by default. No agent may enable spending or expand its own limits.

## Required controls before production

- Per-user/service identity, role-based authorization and ownership checks.
- OAuth 2.0 with least-privilege scopes and encrypted secret storage.
- Approval records bound to an exact action payload and expiry.
- Per-account quotas, rate limits, idempotency keys and replay protection.
- Append-only audit events for decisions and external actions.
- Emergency stop and account/agent suspension.
- Redaction of credentials and sensitive values from logs.
- Human escalation for CAPTCHA, MFA, login and other access challenges.

The current API-key mechanism and action policy are not a complete production security system.
