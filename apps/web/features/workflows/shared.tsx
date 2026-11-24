import { displayError } from "./api";

export const workspaceHref = (organization: string, workflowId?: string, mode = "edit", version?: string) =>
  `${workflowId ? `/workflows/${encodeURIComponent(workflowId)}/${mode}` : "/workflows"}?${new URLSearchParams({
    org: organization, ...(version ? { version } : {}),
  })}`;

export function Alert({ error, retry }: { error: unknown; retry?: () => void }) {
  return <div role="alert" className="feedback error">
    <span>{displayError(error)}</span>
    {retry && <button className="button" onClick={retry}>Try again</button>}
  </div>;
}
