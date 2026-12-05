"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Select } from "@/components/ui/input";
import { api, ApiError, type Account, type ConnectResult, type Platform } from "@/lib/api";
import { TikTokSettings } from "./tiktok-settings";

const PLATFORMS: { id: Platform; name: string; note: string }[] = [
  { id: "youtube", name: "YouTube Shorts", note: "Google OAuth. 100 uploads/day per Google Cloud project." },
  { id: "instagram", name: "Instagram", note: "Business or Creator account (no Facebook Page needed)." },
  { id: "tiktok", name: "TikTok", note: "Content Posting API. Posts are private until TikTok audits your app; Inbox mode sends drafts." },
];

const ERRORS: Record<string, string> = {
  oauth_state_invalid: "That sign-in link is no longer valid. Start the connection again.",
  oauth_state_expired: "The sign-in took too long or was already used. Start again.",
  access_denied: "Permission was not granted on the platform.",
};

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

function Notice() {
  const params = useSearchParams();
  const router = useRouter();
  const connected = params.get("connected");
  const error = params.get("error");
  if (!connected && !error) return null;
  return (
    <Alert tone={error ? "danger" : "success"} className="flex items-center gap-3">
      <span className="flex-1">
        {error
          ? (ERRORS[error] ?? `Connection failed: ${error}`)
          : "Account connected. It starts in dry-run: switch it to live when you are ready."}
      </span>
      <Button size="sm" variant="ghost" onClick={() => router.replace("/accounts")}>Dismiss</Button>
    </Alert>
  );
}

function AccountRow({ a }: { a: Account }) {
  const qc = useQueryClient();
  const [min, setMin] = useState<string | null>(null);
  const patch = useMutation({
    mutationFn: (body: Record<string, unknown>) => api(`/accounts/${a.id}`, { method: "PATCH", body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["accounts"] }),
  });
  const reconnect = useMutation({
    mutationFn: () =>
      api<ConnectResult>(`/accounts/connect/${a.platform}`, {
        method: "POST",
        body: { reconnect_account_id: a.id },
      }),
    onSuccess: (r) => {
      if (r.authorization_url) window.location.assign(r.authorization_url);
    },
  });
  const remove = useMutation({
    mutationFn: () => api(`/accounts/${a.id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["accounts"] }),
  });
  const err = patch.error ?? reconnect.error ?? remove.error;
  return (
    <li className="flex flex-col gap-2 py-3" data-testid={`account-${a.platform}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{a.display_name ?? a.handle}</span>
        <span className="text-sm text-muted">{a.handle}</span>
        <Badge variant="primary">{a.platform}</Badge>
        {a.is_demo && <Badge>demo</Badge>}
        {a.dry_run ? <Badge variant="warning">dry-run</Badge> : <Badge variant="success">live</Badge>}
        {a.status !== "active" && (
          <Badge variant={a.status === "needs_reauth" ? "danger" : "default"}>{a.status}</Badge>
        )}
      </div>
      {a.status === "needs_reauth" && (
        <Alert tone="danger" className="flex items-center gap-3">
          <span className="flex-1">
            The platform rejected this account&apos;s sign-in. Its posts are paused until you reconnect.
          </span>
          <Button size="sm" onClick={() => reconnect.mutate()}>Reconnect</Button>
        </Alert>
      )}
      <div className="flex flex-wrap items-end gap-3 text-sm">
        <div className="flex flex-col gap-1">
          <Label htmlFor={`mode-${a.id}`}>Mode</Label>
          <Select
            id={`mode-${a.id}`}
            className="w-36"
            value={a.mode}
            onChange={(e) => patch.mutate({ mode: e.target.value })}
          >
            <option value="dry_run">Dry-run</option>
            <option value="live" disabled={a.is_demo}>Live</option>
            {a.platform === "tiktok" && <option value="inbox">Inbox (draft)</option>}
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor={`min-${a.id}`}>Posts per day (minimum)</Label>
          <div className="flex gap-2">
            <Input
              id={`min-${a.id}`}
              className="w-20"
              type="number"
              min={0}
              max={100}
              value={min ?? String(a.daily_minimum)}
              onChange={(e) => setMin(e.target.value)}
            />
            {min !== null && (
              <Button size="sm" variant="secondary" onClick={() => { patch.mutate({ daily_minimum: Number(min) }); setMin(null); }}>
                Save
              </Button>
            )}
          </div>
        </div>
        <Button
          size="sm"
          variant="secondary"
          onClick={() => patch.mutate({ paused: a.status !== "paused" })}
        >
          {a.status === "paused" ? "Resume" : "Pause"}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => { if (window.confirm(`Disconnect ${a.handle}?`)) remove.mutate(); }}
        >
          Disconnect
        </Button>
      </div>
      {a.platform === "tiktok" && <TikTokSettings a={a} />}
      {err && <Alert tone="danger">{errText(err)}</Alert>}
    </li>
  );
}

function ConnectCard() {
  const qc = useQueryClient();
  const [firstComment, setFirstComment] = useState(false);
  const connect = useMutation({
    mutationFn: (v: { platform: Platform; demo?: boolean }) =>
      api<ConnectResult>(`/accounts/connect/${v.platform}`, {
        method: "POST",
        body: { demo: v.demo ?? null, features: firstComment && v.platform !== "tiktok" ? ["first_comment"] : [] },
      }),
    onSuccess: (r) => {
      if (r.authorization_url) window.location.assign(r.authorization_url);
      else qc.invalidateQueries({ queryKey: ["accounts"] });
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Connect an account</CardTitle>
        <CardDescription>
          Official sign-in only; PostPilot never sees your password. Without platform keys in .env,
          &quot;Connect&quot; creates a demo account that simulates posting.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="grid gap-3 md:grid-cols-3">
          {PLATFORMS.map((p) => (
            <div key={p.id} className="flex flex-col gap-2 rounded-lg border border-border p-3">
              <span className="font-medium">{p.name}</span>
              <span className="flex-1 text-xs text-muted">{p.note}</span>
              <div className="flex gap-2">
                <Button size="sm" onClick={() => connect.mutate({ platform: p.id })} disabled={connect.isPending}>
                  Connect
                </Button>
                <Button size="sm" variant="ghost" onClick={() => connect.mutate({ platform: p.id, demo: true })}>
                  Add demo
                </Button>
              </div>
            </div>
          ))}
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={firstComment} onChange={(e) => setFirstComment(e.target.checked)} />
          YouTube and Instagram: also ask for permission to post a first comment
        </label>
        {connect.error && <Alert tone="danger">{errText(connect.error)}</Alert>}
      </CardContent>
    </Card>
  );
}

export default function AccountsPage() {
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: () => api<Account[]>("/accounts") });
  return (
    <div className="flex flex-col gap-6">
      <h1 className="text-xl font-semibold">Accounts</h1>
      <Suspense fallback={null}>
        <Notice />
      </Suspense>
      <Card>
        <CardHeader>
          <CardTitle>Connected</CardTitle>
          <CardDescription>
            New accounts start in dry-run. Nothing is posted for real until the account is live
            and POSTPILOT_MODE=live.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {accounts.data?.length === 0 && <p className="text-sm text-muted">No accounts yet.</p>}
          <ul className="divide-y divide-border">
            {accounts.data?.map((a) => <AccountRow key={a.id} a={a} />)}
          </ul>
        </CardContent>
      </Card>
      <ConnectCard />
    </div>
  );
}
