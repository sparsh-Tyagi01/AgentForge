import { Workspace } from "../../features/workflows/workspace";

export default async function Workflows({ searchParams }: { searchParams: Promise<{ org?: string }> }) {
  return <Workspace organization={(await searchParams).org} />;
}
