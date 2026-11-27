# Operate the Stage 17 agent runtime

1. Apply Alembic revision **0015_agent_checkpoints** using the migrator identity. Deploy the API, worker, and orchestrator together. Use the pinned Python lockfile. Keep the external worker queue **workflow.external** subscribed.
2. Use the existing Stage 15 trusted HTTPS LiteLLM origin, organization model assignment, worker-only virtual key, and per-run and daily inference budgets. The agent shares the same admission, token accounting, tariff and breaker as inference nodes. Keep proxy retries, fallback, logging and callbacks disabled.
3. For provider actions configure the Stage 14 connection, resource-bound vault credential, and tool policy. Grant the worker's database role the required SELECT, INSERT, and UPDATE permissions on **agent_checkpoints**. Grant the API role read access. Keep forced row-level security and use a separate migrator.
4. Add **Agents → Agent** to a workflow as an owner or admin. Connect a string to its **input** port. Set **model** to the assigned model ID. In **tools**, enter an object keyed by aliases with action, connection_id, and the binding's typed arguments. For example, an alias named **read_range** can bind **sheets.read_values** to one preconfigured range and use empty arguments.
5. Review, publish, and start the workflow through the normal lifecycle. A write always needs an independent approver and exact-action approval. Resolve the request through the existing run approvals API. The original initiator cannot approve it.

## Limits and recovery

One LangGraph reasoning decision may select a single tool from up to four aliases. The model sees the task and alias catalog. Its decision supplies an alias or ends the graph. The published workflow supplies all arguments and resource bindings. A confirmed tool response yields a server-generated completion statement, tool identifier, attempt ID, and digest. The agent does not send credential material, provider responses, or fixed action arguments back through its reasoning prompt.

Each worker activation has a 23-second ceiling, limited by the workflow deadline. The model call has an eight-second ceiling and the tool has a 12-second ceiling. Approval time counts against the workflow deadline and the policy's approval TTL. Pending approvals release the worker. A resumed worker reconstructs the LangGraph interrupt from the tenant-owned checkpoint, and the gateway revalidates current policy, credentials, and the exact action before dispatch.

PostgreSQL persists an inference reservation and checkpoint before reasoning. A crash before durable reasoning output retains the conservative charge. A crash after a valid decision and before tool arming can resume at the gateway without another model call. After the outbound marker commits, uncertain outcomes use the existing dead-letter and replay warnings. A confirmed final result and its checkpoint commit atomically. Checkpoints are removed along with their run by the existing retention policy.

## Rollback

Disable agent admission during rollout or rollback and drain approvals and runs before replacing services. Back up PostgreSQL. On an unused schema, run **alembic -c apps/api/alembic.ini downgrade 0014_workflow_generation**. The downgrade refuses to remove agent checkpoints, inference history, or published versions referencing the agent. Preserve the schema on a used deployment. A full schema rollback requires a separate verified backup and reconciliation of runs, approvals and provider effects.
