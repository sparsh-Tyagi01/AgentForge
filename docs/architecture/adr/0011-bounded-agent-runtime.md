# Separate workflow orchestration from agent reasoning

The workflow orchestrator remains the owner of run and node lifecycle. The worker invokes LangGraph to make a structured decision and optionally dispatch one action. At an approval boundary LangGraph interrupts. A later worker reconstructs that interrupt from an explicitly versioned PostgreSQL checkpoint and resumes control flow. The invocation-local LangGraph saver contains transient JSON primitives. PostgreSQL holds the durable, leased state and avoids persisting opaque LangGraph objects.

The policy gateway independently reloads the published graph and current checkpoint, then derives the exact allowed action from the checkpoint's alias. It checks the current lease, tenant, initiator, connection binding, scope, policy, quota, and approval. Approval creation and the waiting attempt outcome commit together. Approval consumption, the tool dispatch marker and the armed checkpoint also commit together.

The agent has one reasoning call under the inference ledger and at most one external tool action. A checkpoint recovered before the outbound marker can proceed. The worker never automatically repeats an ambiguous external effect. Tool output is reduced to validated evidence before it reaches the workflow result. Raw provider output and model transcripts are outside the checkpoint.
