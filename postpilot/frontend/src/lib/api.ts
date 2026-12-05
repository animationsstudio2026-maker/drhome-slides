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

/** GET a file (CSV export) with the same auth/workspace headers, as a Blob. */
export async function apiBlob(path: string): Promise<Blob> {
  const headers: Record<string, string> = {};
  const ws = getWorkspaceId();
  if (ws) headers["X-Workspace-Id"] = ws;
  const res = await fetch(`/api/v1${path}`, { headers, credentials: "same-origin" });
  if (!res.ok) throw new ApiError({ status: res.status, code: "http_error", detail: res.statusText });
  return res.blob();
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
  media_settings: MediaSettings;
  role: string | null;
};
export type MediaSettings = {
  loudnorm?: boolean;
  slide_seconds?: number;
  slideshow_audio?: string | null;
  watermark?: { media_id?: string | null; position?: string; opacity?: number; scale?: number; platforms?: string[] } | null;
};
export type LoginResult = {
  two_factor_required: boolean;
  challenge_token: string | null;
  csrf_token: string | null;
  two_factor_setup_required: boolean;
};

/** Multipart upload (media). Same headers as api(), minus the JSON content type. */
export async function upload<T = unknown>(path: string, file: File): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const csrf = readCookie("pp_csrf");
  if (csrf) headers["X-CSRF-Token"] = csrf;
  const ws = getWorkspaceId();
  if (ws) headers["X-Workspace-Id"] = ws;
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`/api/v1${path}`, {
    method: "POST",
    headers,
    credentials: "same-origin",
    body: form,
  });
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

export type Platform = "youtube" | "instagram" | "tiktok";
export type Account = {
  id: string;
  platform: Platform;
  handle: string;
  display_name: string | null;
  avatar_url: string | null;
  status: string;
  status_reason: string | null;
  mode: "dry_run" | "live" | "inbox";
  is_demo: boolean;
  dry_run: boolean;
  scopes: string[];
  timezone: string | null;
  daily_minimum: number;
  warn_above: number;
  access_expires_at: string | null;
  platform_meta: Record<string, unknown>;
  created_at: string;
};
export type ConnectResult = { authorization_url: string | null; account: Account | null };
export type Media = {
  id: string;
  kind: string;
  status: string;
  filename: string | null;
  mime: string | null;
  size: number | null;
  duration_ms: number | null;
  width: number | null;
  height: number | null;
  error: string | null;
  created_at: string;
  url: string | null;
  thumbnail_url: string | null;
  duplicate_of: string | null;
};
export type Variant = {
  platform: Platform;
  title: string | null;
  caption: string;
  hashtags: string[];
  first_comment: string | null;
  options: Record<string, unknown>;
};
export type Publication = {
  id: string;
  post_id: string;
  social_account_id: string;
  platform: Platform;
  scheduled_at: string;
  state: string;
  state_reason: string | null;
  attempt_count: number;
  next_attempt_at: string | null;
  remote_url: string | null;
  published_at: string | null;
  last_error_code: string | null;
  last_error_message: string | null;
  dry_run: boolean;
  warnings: string[];
};
export type Post = {
  id: string;
  status: string;
  kind: string;
  title_internal: string | null;
  tags: string[];
  source: string;
  created_at: string;
  media: Media[];
  variants: Variant[];
  publications: Publication[];
  warnings: string[];
};
