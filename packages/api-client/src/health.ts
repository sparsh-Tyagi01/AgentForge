import type { components } from "./schema";

type Health = components["schemas"]["HealthResponse"];
export function healthPayload(service: Health["service"]): Health {
  return { status: "ok", service, contract_version: 1 };
}
