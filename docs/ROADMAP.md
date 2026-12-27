# Delivery roadmap

The phases are sequential at the capability level; implementation may batch independent work where dependencies permit. OMEGA AUTONOMOUS is autonomous by default for routine authorised work. Human approval is reserved for narrow, material-risk boundaries rather than ordinary operational decisions.

1. **Core infrastructure:** API, authentication foundation, database schema and migrations, model-provider interface, durable task persistence, idempotent task API, transactional outbox, leases, retries, deadlines, cancellation, dead-letter handling and cloud packaging.
2. **Autonomous intelligence:** master orchestrator, agent registry, specialised agents, planning, delegation, coordination, persistent memory and domain-specific independent result verification.
3. **Application connectors:** OAuth lifecycle, social, messaging, email, productivity and business integrations.
4. **Autonomous execution:** browser sessions, DOM-first interaction with visual fallback, action verification, schedules, retries and recovery.
5. **Security and governance:** enforceable capability permissions, narrowly scoped approvals, quotas, secret management, append-only audit events, emergency stop and independent policy enforcement.
6. **Admin console:** responsive dashboard for agents, tasks, integrations, approvals, logs, experiment history and operational analytics.
7. **Advanced autonomy and evolution:** proactive discovery within objectives, adaptive planning, autonomous experimentation, self-programming, agent generation, model/tool/workflow optimisation and the Autonomous Evolution Engine.
8. **Production hardening:** security and load tests, backup/restore, observability, incident response, reproducible evaluation, automatic rollback and governed release.

## Autonomous operating model

- Routine authorised work is executed without repeated human approval.
- Agents independently plan, delegate, select registered tools, execute, recover and verify within their assigned capabilities.
- The Autonomous Evolution Engine follows an observe → diagnose → design → programme → test → evaluate → improve cycle.
- Code and configuration changes are developed in isolation, independently tested and measured against a baseline.
- Agents cannot modify governance policy, grant themselves permissions, approve their own restricted actions, bypass access controls or authorise spending.
- Financial transactions, paid resources and materially sensitive actions remain subject to explicit authorisation.
- Learning and optimisation use recorded outcomes and provenance. Automatic model-weight training is not assumed; it requires suitable data, evaluation, licensing and compute.

See [Autonomy and Evolution](AUTONOMY_AND_EVOLUTION.md) for the full architecture.

## Engineering gates

- No production multi-worker deployment until durable task persistence, idempotency, transactional outbox delivery and recovery are implemented and tested.
- Outbox delivery is at-least-once; every consumer must deduplicate using the immutable event key before triggering side effects.
- No external side-effecting action without an authenticated principal, policy decision, idempotency strategy and audit record.
- No spend-enabled capability until explicit limits and approval controls are implemented and tested.
- Browser automation must stop and escalate on authentication challenges or access controls; it must not bypass them.
- Agent-reported completion is not verified completion; independent checks determine the verified state.
- Self-modifying code must pass isolated tests, security checks and independent evaluation before release.
- Benchmark browser workflows and model/tool changes against comparable baselines before making efficiency claims.


## Verification implementation status

The initial structural verification service is being added in Phase 2. It
separates worker completion from verified completion, requires a different
verifier identity, records named checks and audit provenance, and protects
verification records from ordinary PostgreSQL mutation. Domain-specific factual
validators and source-level verification remain outstanding.
