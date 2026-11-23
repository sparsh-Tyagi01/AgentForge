import { describe, expect, it } from "vitest";
import { GET } from "./route";

describe("web liveness contract", () => {
  it("returns a non-cacheable, credential-free versioned response", async () => {
    const response = GET();
    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(await response.json()).toEqual({ status: "ok", service: "web", contract_version: 1 });
  });
});
