# Delivery roadmap

The phases are sequential at the capability level; implementation may batch independent work where dependencies permit.

1. **Core infrastructure:** API, authentication foundation, database schema and migrations, model-provider interface, durable task persistence, workflow engine, cloud packaging.
2. **Autonomous intelligence:** master orchestrator, specialised agents, planning, delegation, coordination, persistent memory.
3. **Application connectors:** OAuth lifecycle, social, messaging, email, productivity and business integrations.
4. **Autonomous execution:** browser sessions, DOM-first interaction with visual fallback, action verification, schedules, retries and recovery.
5. **Security and governance:** enforceable permissions, approval workflows, quotas, secret management, immutable audit events, emergency stop.
6. **Admin console:** responsive dashboard for agents, tasks, integrations, approvals, logs and analytics.
7. **Advanced autonomy:** proactive discovery within explicit objectives, adaptive planning, resource and cost controls.
8. **Production hardening:** security and load tests, backup/restore, observability, incident response, rollback and release.

## Engineering gates

- No production multi-worker deployment while objectives use process-local memory.
- No external side-effecting action without an authenticated principal, policy decision, idempotency strategy and audit record.
- No spend-enabled capability until explicit limits and approval controls are implemented and tested.
- Browser automation must stop and escalate on authentication challenges or access controls; it must not bypass them.
- Benchmark browser workflows against a comparable authorised baseline before making efficiency claims.
