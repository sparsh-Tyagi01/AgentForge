import type { components } from "@agentforge/api-client/schema";

type Schema<T extends keyof components["schemas"]> = components["schemas"][T];
export type Draft = Omit<Schema<"DraftDocument">, "nodes"> & { nodes: GraphNode[] };
export type Workflow = Schema<"WorkflowDetail">;
export type Manifest = Schema<"NodeDescription">;
export type Port = Schema<"PortDescription">;
export type GraphNode = Omit<Schema<"NodeV1">, "config"> & { config: Record<string, JsonValue> };
export type GraphEdge = Schema<"EdgeV1">;
export type Position = Schema<"NodePosition">;
export type Issue = Schema<"Issue">;
export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };
export type Release = Schema<"VersionDetail">;
export type Session = Schema<"SessionOutput">;
export type InboxItem = Schema<"InboxItem">;
export type InviteInput = Schema<"InviteInput">;
export type TeamRole = Schema<"WorkflowEditorContext">["role"];
export type Run = Schema<"RunDetail">;
export type Generation = Schema<"GenerationResult">;
export type EvaluationReport = Schema<"EvaluationReport">;
export type InferenceSpend = Schema<"InferenceSpend">;
export type EvaluationMetrics = Schema<"Metrics">;
export type EvaluationProportion = Schema<"Proportion">;

export const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function object(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : undefined;
}

export function isJson(value: unknown, depth = 0): value is JsonValue {
  if (depth > 40) return false;
  if (value === null || typeof value === "boolean" || typeof value === "string") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every((part) => isJson(part, depth + 1));
  const fields = object(value);
  return Boolean(fields && Object.values(fields).every((part) => isJson(part, depth + 1)));
}

function issuesFrom(value: unknown): Issue[] {
  const body = object(value);
  const issues = (object(body?.validation) ?? body)?.errors;
  if (!Array.isArray(issues)) return [];
  return issues.slice(0, 64).flatMap((issue: unknown) => {
    const info = object(issue);
    return info && typeof info.code === "string" && typeof info.message === "string" &&
      typeof info.path === "string" ? [{ code: info.code, message: info.message, path: info.path }] : [];
  });
}

export class ApiError extends Error {
  constructor(readonly status: number, readonly issues: Issue[] = [], readonly requestId?: string) {
    super(status === 401 ? "Your session has expired. Sign in again to continue."
      : status === 403 ? "You do not have permission to make this change."
      : status === 404 ? "This resource is unavailable in the selected organization."
      : status === 409 ? "The workflow changed on the server. Review the latest draft."
      : status === 422 ? "The server could not validate this change."
      : status === 429 ? "The server is busy. Try again shortly."
      : "AgentForge could not complete the request. Try again.");
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      ...init, credentials: "same-origin", cache: "no-store", signal: init?.signal ?? AbortSignal.timeout(15000),
      headers: { Accept: "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError(0);
  }
  const payload: unknown = await response.json().catch(() => undefined);
  const requestId = response.headers.get("X-Request-ID");
  if (!response.ok || payload === undefined) {
    throw new ApiError(response.ok ? 502 : response.status, issuesFrom(payload), requestId && uuid.test(requestId) ? requestId : undefined);
  }
  return payload as T;
}

function write(method: "POST" | "PATCH", csrf: string, body?: JsonValue, key?: string): RequestInit {
  return {
    method,
    headers: {
      "X-CSRF-Token": csrf,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(key ? { "Idempotency-Key": key } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  };
}

const org = (id: string) => `/organizations/${encodeURIComponent(id)}`;
const evaluationDatasets = (id: string) => `${org(id)}/evaluations/datasets`;
const evaluationDataset = (organization: string, id: string) =>
  `${evaluationDatasets(organization)}/${encodeURIComponent(id)}`;
const evaluationRun = (organization: string, dataset: string, run: string) =>
  `${evaluationDataset(organization, dataset)}/runs/${encodeURIComponent(run)}`;
const workflows = (id: string) => `${org(id)}/workflows`;
const workflow = (organization: string, id: string) => `${workflows(organization)}/${encodeURIComponent(id)}`;

export const api = {
  approvalInbox: (organization: string, offset: number) => request<InboxItem[]>(
    `${org(organization)}/approval-inbox?offset=${offset}`),
  decideApproval: (organization: string, item: InboxItem, decision: "APPROVE" | "REJECT", csrf: string) =>
    request<Schema<"ApprovalOutput">>(
      `${org(organization)}/runs/${encodeURIComponent(item.approval.run_id)}/approvals/${encodeURIComponent(item.approval.id)}/decision`,
      write("POST", csrf, { decision, action_hash: item.approval.action_hash })),
  quotas: (organization: string) => request<Schema<"QuotaStatus">>(`${org(organization)}/quotas`),
  issueInvitation: (organization: string, email: string, role: InviteInput["role"], csrf: string, key: string) =>
    request<Schema<"InviteIssued">>(`${org(organization)}/invitations`, write("POST", csrf, { email, role }, key)),
  acceptInvitation: (organization: string, token: string, csrf: string) =>
    request<Schema<"MembershipOutput">>(`${org(organization)}/invitations/accept`, write("POST", csrf, { token })),
  workflowAssets: (organization: string, offset: number) => request<Schema<"AssetOutput">[]>(
    `${org(organization)}/workflow-assets?offset=${offset}`),
  useWorkflowAsset: (organization: string, id: string, name: string, csrf: string, key: string) =>
    request<Workflow>(`${org(organization)}/workflow-assets/${encodeURIComponent(id)}/instantiate`,
      write("POST", csrf, { name }, key)),
  createTemplate: (organization: string, release: Release, csrf: string, key: string) =>
    request<Schema<"AssetOutput">>(`${org(organization)}/workflow-templates`,
      write("POST", csrf, { workflow_id: release.workflow_id, version_id: release.id }, key)),
  cloneWorkflow: (organization: string, release: Release, name: string, csrf: string, key: string) =>
    request<Workflow>(`${workflows(organization)}/clone`,
      write("POST", csrf, { workflow_id: release.workflow_id, version_id: release.id, name }, key)),
  inferenceSpend: (organization: string) => request<InferenceSpend>(
    `${org(organization)}/inference/spend`),
  session: () => request<Session>("/auth/me"),
  datasets: (organization: string, offset = 0) => request<Schema<"DatasetSummary">[]>(
    `${evaluationDatasets(organization)}?offset=${offset}`),
  evaluations: (organization: string, dataset: string, offset = 0) =>
    request<Schema<"EvaluationSummary">[]>(`${evaluationDataset(organization, dataset)}/runs?offset=${offset}`),
  evaluation: (organization: string, dataset: string, run: string) =>
    request<EvaluationReport>(evaluationRun(organization, dataset, run)),
  evaluationComparison: (organization: string, dataset: string, baseline: string, candidate: string) =>
    request<Schema<"Comparison">>(`${evaluationDataset(organization, dataset)}/comparison?${new URLSearchParams({ baseline, candidate })}`),
  evaluationReviews: (organization: string, dataset: string, run: string, key: string, offset = 0) =>
    request<Schema<"ReviewView">[]>(`${evaluationRun(organization, dataset, run)}/cases/${encodeURIComponent(key)}/reviews?offset=${offset}`),
  organizations: (offset = 0) => request<Schema<"OrganizationOutput">[]>(`/organizations?limit=100&offset=${offset}`),
  newOrganization: (name: string, csrf: string, key: string) => request<Schema<"OrganizationOutput">>(
    "/organizations", write("POST", csrf, { name }, key)),
  generationModels: (organization: string) => request<string[]>(`${org(organization)}/workflow-generations/models`),
  generate: (organization: string, prompt: string, model: string, csrf: string, key: string) =>
    request<Generation>(`${org(organization)}/workflow-generations`, {
      ...write("POST", csrf, { prompt, model }, key), signal: AbortSignal.timeout(30000),
    }),
  context: (organization: string) => request<Schema<"WorkflowEditorContext">>(`${workflows(organization)}/editor-context`),
  workflows: (organization: string, offset = 0) => request<Schema<"WorkflowPage">>(
    `${workflows(organization)}?offset=${offset}`),
  workflow: (organization: string, id: string) => request<Workflow>(workflow(organization, id)),
  create: (organization: string, draft: Draft, csrf: string, key: string) => request<Workflow>(
    workflows(organization), write("POST", csrf, draft, key)),
  save: (organization: string, id: string, draft: Draft, expected_revision: number, csrf: string) =>
    request<Workflow>(workflow(organization, id), write("PATCH", csrf, { draft, expected_revision })),
  validate: (organization: string, id: string, csrf: string) => request<Schema<"CompilationResult">>(
    `${workflow(organization, id)}/validate`, write("POST", csrf)),
  publish: (organization: string, id: string, expected_revision: number, csrf: string, key: string) =>
    request<Release>(`${workflow(organization, id)}/publish`, write("POST", csrf, { expected_revision }, key)),
  versions: (organization: string, id: string, offset = 0) => request<Schema<"VersionPage">>(
    `${workflow(organization, id)}/versions?offset=${offset}`),
  version: (organization: string, id: string, version: string) => request<Release>(
    `${workflow(organization, id)}/versions/${encodeURIComponent(version)}`),
  run: (organization: string, id: string) => request<Run>(`${org(organization)}/runs/${encodeURIComponent(id)}`),
  startRun: (organization: string, id: string, version_id: string, csrf: string, key: string) =>
    request<Schema<"RunSummary">>(`${workflow(organization, id)}/runs`,
      write("POST", csrf, { version_id }, key)),
};

export function displayError(error: unknown): string {
  if (!(error instanceof ApiError)) return "AgentForge could not complete the request. Try again.";
  return error.requestId ? `${error.message} Request ID ${error.requestId}.` : error.message;
}
