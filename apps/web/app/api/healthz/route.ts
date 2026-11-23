import { healthPayload } from "@agentforge/api-client/health";

export const dynamic = "force-dynamic";
export function GET() {
  return Response.json(healthPayload("web"), {
    headers: { "Cache-Control": "no-store" },
  });
}
