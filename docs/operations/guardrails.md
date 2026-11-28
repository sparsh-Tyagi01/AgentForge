# Deploy and operate guardrails

Apply **0017_guardrail_rates** and deploy matching API and workflow workers. Give runtime roles SELECT, INSERT and UPDATE on the forced-RLS guardrail rate table. The table holds at most three current counters per organization.

| Environment setting | Default | Counted work |
| --- | --- | --- |
| AGENTFORGE_GUARDRAIL_SEARCH_PER_MINUTE | 60 | Knowledge API and grounded-agent searches combined |
| AGENTFORGE_GUARDRAIL_GENERATION_PER_MINUTE | 12 | Newly admitted workflow generation requests |
| AGENTFORGE_GUARDRAIL_TOOL_DISPATCHES_PER_MINUTE | 120 | Authorized outbound tool dispatches across runs |
| AGENTFORGE_GUARDRAIL_TOOL_ALLOWLIST | Empty map | Optional organization UUID to explicit list of registered tools |

An omitted organization uses its existing catalog eligibility and gateway controls. An explicit empty list disables its outbound tools. Apply allowlists to both API and worker deployments. They can only narrow grants. Approvals remain conditional on live membership, policy, resources, arguments, expiry and the outbound marker. A quota denial leaves an existing approval unconsumed. Request shapes, limits and allowlisted operations remain in OpenAPI.

Use private worker networking and restrict outbound connections with a firewall or managed egress layer. Permit only necessary platform dependencies and approved outbound routes. Deny access to private, link-local, reserved and infrastructure endpoints from the generic HTTP path. Keep trusted identity and provider clients on explicit endpoints. Test egress policy and any exception for workload identity separately. The generic HTTP adapter pins one validated public IPv4 destination and verifies the original DNS name with TLS. Every redirect is rejected.

Alarm on repeated guardrail_rate_denied events, tool decisions with protected-data or policy reasons, and unexpected outbound attempts. Keep HTTP wire debugging and provider callbacks off. Inspect correlation and action IDs instead of raw requests. During incident response, narrow the tenant tool allowlist, pause affected workflows, revoke relevant approvals and rotate credentials through the vault. Review uncertain provider effects before replay.

For rollback, drain work and remove Stage 19 application versions from service before downgrading to **0016_knowledge**. The downgrade removes rate counters only. The earlier PostgreSQL workflows, budgets, approvals and knowledge records remain intact. Rolling back application controls requires compensating protection at ingress and egress.
