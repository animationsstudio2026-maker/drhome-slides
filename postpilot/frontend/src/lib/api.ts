// Thin fetch wrapper: same-origin cookies, CSRF header, workspace header, problem+json errors.

export type Problem = {
  status: number;
  code: string;
  detail: string;
  hint?: string;
  [key: string]: unknown;
};

export class ApiError extends Error {
  status: number;
  code: string;
  hint?: string;
  body: Problem;

  constructor(body: Problem) {
    super(body.detail || body.code);
    this.status = body.status;
    this.code = body.code;
    this.hint = body.hint;
    this.body = body;
  }
}

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const WS_KEY = "pp.workspace";

export function readCookie(name: string): string | undefined {
  if (typeof document === "undefined") return undefined;
  const hit = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return hit ? decodeURIComponent(hit.slice(name.length + 1)) : undefined;
}

export function getWorkspaceId(): string | null {
  return typeof window === "undefined" ? null : window.localStorage.getItem(WS_KEY);
}

export function setWorkspaceId(id: string | null) {
  if (id) window.localStorage.setItem(WS_KEY, id);
  else window.localStorage.removeItem(WS_KEY);
}

export async function api<T = unknown>(
  path: string,
  init: { method?: string; body?: unknown; headers?: Record<string, string> } = {},
): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers: Record<string, string> = { Accept: "application/json", ...init.headers };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  if (UNSAFE.has(method)) {
    const csrf = readCookie("pp_csrf");
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  const ws = getWorkspaceId();
  if (ws && !headers["X-Workspace-Id"]) headers["X-Workspace-Id"] = ws;

  const res = await fetch(`/api/v1${path}`, {
    method,
    headers,
    credentials: "same-origin",
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  const data = text ? JSON.parse(text) : undefined;
  if (!res.ok) {
    throw new ApiError(
      data && typeof data === "object" && "code" in data
        ? (data as Problem)
        : { status: res.status, code: "http_error", detail: res.statusText },
    );
  }
  return data as T;
}

export type Membership = { workspace_id: string; workspace_name: string; role: string };
export type Me = {
  id: string;
  email: string;
  display_name: string | null;
  totp_enabled: boolean;
  two_factor_setup_required: boolean;
  csrf_token: string | null;
  memberships: Membership[];
};
export type Workspace = {
  id: string;
  name: string;
  slug: string;
  timezone: string;
  approval_required: boolean;
  kill_switch: boolean;
  guardrails: Record<string, unknown>;
  brand_voice: Record<string, unknown>;
  role: string | null;
};
export type LoginResult = {
  two_factor_required: boolean;
  challenge_token: string | null;
  csrf_token: string | null;
  two_factor_setup_required: boolean;
};
