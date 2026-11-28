# Run and operate evaluations

Run the checked-in component corpus with the pinned Python environment.

```sh
uv run --frozen python scripts/evaluate.py > component-report.json
```

The command returns a failing status when the deterministic gate fails. The JSON includes the dataset digest, evaluator version, prompt and compiler revisions, case checks, and confidence intervals. The [component corpus](../../packages/evaluation-datasets/component-regression.v1.json) covers graph compilation, classification and extraction contracts, redaction, and adversarial rejection. The [workflow corpus](../../packages/evaluation-datasets/workflow-regression.v1.json) runs against the real runtime and PostgreSQL in CI using provider fixtures. It covers approved and denied tools, duplicate delivery, classification, and a complete inference workflow. The [retrieval corpus](../../packages/evaluation-datasets/retrieval-regression.v1.json) checks pgvector ranking and a grounded workflow with real citation binding. The [trajectory corpus](../../packages/evaluation-datasets/agent-trajectory.v1.json) checks a pinned agent selection, approval consumption and step budget. The existing crash-recovery gates remain in CI. Set `AGENTFORGE_EVALUATION_REPORT_PATH` for the integration test to export the workflow report to a chosen path.

For tenant workloads, keep dataset definitions in source control and use synthetic records or approved redacted fixtures. Register each new version independently. Start controlled workflow executions with the existing runtime and submit their terminal run IDs in the evaluation request. Use **Evaluations** in the workspace to compare two reports with the same dataset version. Preserve the dataset digest and workflow, tool, prompt, and model revisions along with any exported report.

Per-tenant admission is six deterministic runs per rolling minute. Datasets support up to 24 cases and requests up to 96 KiB. Gates require the configured pass threshold, zero authorization evidence failures, and complete results. An adversarial failure or missing required evidence fails the gate regardless of its aggregate score. A baseline comparison also fails if any previously passing case regresses. The audit-based unauthorized dispatch metric measures fencing and policy evidence. It cannot confirm what occurred inside a third-party system. Retain tool audit events as long as source runs used for evaluation.

## Confidence and judge calibration

Report counts, denominators, and 95% Wilson intervals for proportions. Empty samples have no rate. Tool accuracy compares positional selections, including missing and extra calls. Workflow validity measures component compiler cases. Adversarial rates cover the supplied cases. P95 latency uses nearest rank; recorded or conservatively reserved inference charges and other retained USD usage contribute to cost per successful metered workflow. Confidence intervals describe the measured sample under a binomial model. Small or correlated suites leave substantial uncertainty.

The optional judge uses a versioned factual-adequacy rubric and eight labelled synthetic controls mixed with one answer. It withholds the grade unless at least seven controls are within one rubric point of their independent labels. Each response records the number of controls, observed agreement, interval, prompt revision, rubric revision, calibration version and configured upstream revision. This measures control agreement for the request. Domain-specific judge quality requires reviewer-labelled examples representative of that domain. Judge grades are advisory.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `AGENTFORGE_EVALUATION_JUDGE_KEYS` | `{}` | Organization UUID to dedicated LiteLLM virtual key. Keys must differ from all other feature keys. |
| `AGENTFORGE_EVALUATION_JUDGE_REQUESTS_PER_DAY` | 12 | Maximum judge requests per tenant over 24 hours |
| `AGENTFORGE_EVALUATION_JUDGE_SPEND_MICROUSD_PER_DAY` | 100000 | Maximum admitted judge spend per tenant over 24 hours, in millionths of a US dollar |

Configure the model in the existing LiteLLM tenant catalog with a pinned upstream revision and a dedicated judge key restricted by the proxy to that deployment. Run without this key to keep subjective reviews disabled. A judge request has a single call and an eight-second deadline. Its maximum cost is held before invoking the provider and remains charged if metering is unavailable. A stopped request with unknown outcome expires from pending after 30 seconds and is ineligible for automatic retry. Run a fresh evaluation to request another grade. Only the selected answer and reference are sent after credential and PII guardrails. Operators still control which data may be sent under their policies.

## Migration and rollback

Apply revision `0018_evaluation_reviews` before deploying the matching API and workers. The migration adds forced-RLS review storage, terminal report protections, an index for tool evidence lookup, and a nullable upstream revision on inference calls. Provide the application role access to review rows and the existing evaluation tables. The audit index is built transactionally and can briefly block writes to the audit table. Schedule the migration accordingly for large installations.

Application rollback can leave the additive schema in place. To roll back the schema, stop matching API and worker versions, archive any reviews and revision evidence to retain, and downgrade to `0017_guardrail_rates`. The downgrade removes reviews, the new index, and recorded per-call upstream revision. It keeps existing datasets and completed report snapshots. Existing evaluation retention removes reviews with their parent result.
