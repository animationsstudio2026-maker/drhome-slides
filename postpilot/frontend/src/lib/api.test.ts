import { describe, expect, it, vi } from "vitest";
import { api, ApiError, setWorkspaceId } from "./api";

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn().mockImplementation(async () =>
    new Response(body === undefined ? null : JSON.stringify(body), { status }),
  );
  vi.stubGlobal("fetch", fn);
  return fn;
}

describe("api client", () => {
  it("prefixes /api/v1 and sends JSON", async () => {
    const f = mockFetch(200, { ok: true });
    await expect(api("/x", { method: "POST", body: { a: 1 } })).resolves.toEqual({ ok: true });
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("/api/v1/x");
    expect(init.body).toBe('{"a":1}');
    expect(init.headers["Content-Type"]).toBe("application/json");
  });

  it("adds CSRF header on unsafe methods only", async () => {
    document.cookie = "pp_csrf=tok123";
    const f = mockFetch(200, {});
    await api("/a");
    expect(f.mock.calls[0][1].headers["X-CSRF-Token"]).toBeUndefined();
    await api("/a", { method: "DELETE" });
    expect(f.mock.calls[1][1].headers["X-CSRF-Token"]).toBe("tok123");
  });

  it("sends the selected workspace", async () => {
    setWorkspaceId("ws-1");
    const f = mockFetch(200, {});
    await api("/a");
    expect(f.mock.calls[0][1].headers["X-Workspace-Id"]).toBe("ws-1");
  });

  it("throws ApiError with problem details", async () => {
    mockFetch(403, { status: 403, code: "forbidden", detail: "Nope", hint: "Ask an owner" });
    const err = (await api("/a").catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("forbidden");
    expect(err.hint).toBe("Ask an owner");
  });

  it("returns undefined on 204", async () => {
    mockFetch(204, undefined);
    await expect(api("/a", { method: "DELETE" })).resolves.toBeUndefined();
  });
});
