import { Workspace } from "../../features/workflows/workspace";

export default async function Evaluations({ searchParams }: { searchParams: Promise<{ org?: string }> }) {
  return <Workspace organization={(await searchParams).org} mode="evaluations" />;
}
