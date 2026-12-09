import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiBase, buildUrl, get, post } from "./api";

function respond(status: number, body: unknown): typeof fetch {
  return vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("buildUrl", () => {
  it("drops empty parameters and encodes the rest", () => {
    const url = buildUrl("http://api.test", "/v1/alerts", { type: "new_vendor", severity: "", cursor: null, limit: 25 });
    expect(url).toBe("http://api.test/v1/alerts?type=new_vendor&limit=25");
  });

  it("reads the base URL from the environment without a trailing slash", () => {
    vi.stubEnv("NEXT_PUBLIC_TALLY_API", "https://tally.example.test/");
    expect(apiBase()).toBe("https://tally.example.test");
  });

  it("uses the page's own origin when the API is served alongside the dashboard", () => {
    expect(apiBase("/")).toBe(window.location.origin);
  });
});

describe("responses", () => {
  it("returns the envelope for a supported schema version", async () => {
    const body = { schema_version: "1.0", data: { status: "ok" }, next_cursor: null };
    await expect(get("/v1/health", {}, respond(200, body))).resolves.toEqual(body);
  });

  it("turns the error envelope into an ApiError with its code", async () => {
    const fetcher = respond(409, { schema_version: "1.0", error: { code: "stale_cursor", message: "start again" } });
    const err = await get("/v1/review", { cursor: "x" }, fetcher).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 409, code: "stale_cursor", message: "start again" });
  });

  it("handles FastAPI validation errors and non-JSON bodies", async () => {
    const invalid = await get("/v1/alerts", {}, respond(422, { detail: [{ msg: "too big" }] })).catch((e: unknown) => e);
    expect(invalid).toMatchObject({ status: 422, code: "http_error" });
    const html = vi.fn(async () => new Response("<html>", { status: 502 }));
    const bad = await get("/v1/health", {}, html).catch((e: unknown) => e);
    expect(bad).toMatchObject({ status: 502, code: "bad_response" });
  });

  it("rejects an unknown major schema version", async () => {
    const err = await get("/v1/health", {}, respond(200, { schema_version: "2.0", data: {} })).catch((e: unknown) => e);
    expect(err).toMatchObject({ code: "schema_version" });
  });

  it("posts JSON", async () => {
    const fetcher = respond(200, { schema_version: "1.0", data: { answer: "ok" } });
    await post("/v1/ask", { question: "cash?" }, fetcher);
    const [, init] = (fetcher as unknown as { mock: { calls: [string, RequestInit][] } }).mock.calls[0]!;
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ question: "cash?" }));
  });
});
