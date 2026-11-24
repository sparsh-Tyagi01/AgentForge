import { Workspace } from "../../../../features/workflows/workspace";

export default async function WorkflowPage({ params, searchParams }: {
  params: Promise<{ id: string }>; searchParams: Promise<{ org?: string; version?: string }>;
}) {
  const [{ id }, request] = await Promise.all([params, searchParams]);
  return <Workspace organization={request.org} workflowId={id} version={request.version} mode="versions" />;
}
