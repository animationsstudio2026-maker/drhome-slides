"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSystemStatus } from "@/components/app-shell";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Select } from "@/components/ui/input";
import { api, ApiError, upload, type Media, type MediaSettings } from "@/lib/api";
import { useWorkspace } from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";
import { BrandVoiceCard, LibraryCard, NotificationsCard } from "./automation-cards";
import { BufferImportCard, SettingsTransferCard } from "./migration-cards";

type Member = { user_id: string; email: string; display_name: string | null; role: string; totp_enabled: boolean };
type Token = {
  id: string; name: string; kind: string; prefix: string; scopes: string[];
  created_at: string; last_used_at: string | null; revoked_at: string | null;
};
type SessionRow = { id: string; ip: string | null; user_agent: string | null; created_at: string; last_seen_at: string | null; current: boolean };

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

function WorkspaceCard() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const [name, setName] = useState<string | null>(null);
  const [tz, setTz] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => api(`/workspaces/${ws.data!.id}`, {
      method: "PATCH",
      body: { name: name ?? ws.data!.name, timezone: tz ?? ws.data!.timezone },
    }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const approval = useMutation({
    mutationFn: (on: boolean) => api(`/workspaces/${ws.data!.id}`, { method: "PATCH", body: { approval_required: on } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["workspace"] }),
  });
  if (!ws.data) return null;
  return (
    <Card>
      <CardHeader><CardTitle>Workspace</CardTitle><CardDescription>Name and time zone used for scheduling.</CardDescription></CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="grid gap-3 md:grid-cols-2">
          <div className="flex flex-col gap-1.5"><Label htmlFor="ws-name">Name</Label>
            <Input id="ws-name" value={name ?? ws.data.name} onChange={(e) => setName(e.target.value)} /></div>
          <div className="flex flex-col gap-1.5"><Label htmlFor="ws-tz">Time zone (IANA)</Label>
            <Input id="ws-tz" value={tz ?? ws.data.timezone} onChange={(e) => setTz(e.target.value)} /></div>
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={ws.data.approval_required}
            onChange={(e) => approval.mutate(e.target.checked)}
          />
          Require approval: new posts wait in Approvals until an owner or approver approves them
        </label>
        {(save.error ?? approval.error) && <Alert tone="danger">{errText(save.error ?? approval.error)}</Alert>}
        <div><Button onClick={() => save.mutate()} disabled={save.isPending}>Save</Button></div>
      </CardContent>
    </Card>
  );
}

type Watch = { id: string; path: string; enabled: boolean; auto_schedule: boolean; last_scan_at: string | null; last_error: string | null };

function MediaCard() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const [draft, setDraft] = useState<MediaSettings | null>(null);
  const cur: MediaSettings = draft ?? ws.data?.media_settings ?? {};
  const wm = cur.watermark ?? {};
  const save = useMutation({
    mutationFn: () => api(`/workspaces/${ws.data!.id}`, { method: "PATCH", body: { media_settings: cur } }),
    onSuccess: () => { setDraft(null); qc.invalidateQueries({ queryKey: ["workspace"] }); },
  });
  const logo = useMutation({
    mutationFn: (f: File) => upload<Media>("/media", f),
    onSuccess: (m) => setDraft({ ...cur, watermark: { ...wm, media_id: m.id } }),
  });
  if (!ws.data) return null;
  return (
    <Card>
      <CardHeader><CardTitle>Media</CardTitle>
        <CardDescription>Every post is converted for each platform (1080×1920, H.264, AAC, 30–60 fps). These are the extras.</CardDescription></CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={cur.loudnorm ?? true} onChange={(e) => setDraft({ ...cur, loudnorm: e.target.checked })} />
          Even out loudness (−14 LUFS, the level the platforms play at)
        </label>
        <div className="flex items-center gap-2">
          <Label htmlFor="slide-s">Seconds per slide (carousel → YouTube Short)</Label>
          <Input id="slide-s" type="number" min={1} max={15} step={0.5} className="w-24" value={cur.slide_seconds ?? 3}
            onChange={(e) => setDraft({ ...cur, slide_seconds: Number(e.target.value) })} />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span>Watermark / logo:</span>
          {wm.media_id ? <Badge variant="success">set</Badge> : <Badge>none</Badge>}
          <Input type="file" accept="image/png,image/webp" aria-label="Logo file" className="w-64"
            onChange={(e) => e.target.files?.[0] && logo.mutate(e.target.files[0])} />
          <Select aria-label="Logo position" className="w-40" value={wm.position ?? "bottom-right"}
            onChange={(e) => setDraft({ ...cur, watermark: { ...wm, position: e.target.value } })}>
            {["bottom-right", "bottom-left", "top-right", "top-left", "center"].map((p) => <option key={p}>{p}</option>)}
          </Select>
          {wm.media_id && <Button size="sm" variant="ghost" onClick={() => setDraft({ ...cur, watermark: null })}>Remove</Button>}
        </div>
        {(save.error || logo.error) && <Alert tone="danger">{errText(save.error ?? logo.error)}</Alert>}
        <div><Button onClick={() => save.mutate()} disabled={!draft || save.isPending}>Save media settings</Button></div>
      </CardContent>
    </Card>
  );
}

function WatchFoldersCard() {
  const qc = useQueryClient();
  const [path, setPath] = useState("");
  const list = useQuery({ queryKey: ["watch"], queryFn: () => api<Watch[]>("/watch-folders") });
  const refresh = () => qc.invalidateQueries({ queryKey: ["watch"] });
  const add = useMutation({
    mutationFn: () => api("/watch-folders", { method: "POST", body: { path } }),
    onSuccess: () => { setPath(""); refresh(); },
  });
  const del = useMutation({ mutationFn: (id: string) => api(`/watch-folders/${id}`, { method: "DELETE" }), onSuccess: refresh });
  const scan = useMutation({
    mutationFn: (id: string) => api<{ imported: string[]; scheduled: number; waiting: number }>(`/watch-folders/${id}/scan`, { method: "POST" }),
    onSuccess: refresh,
  });
  return (
    <Card>
      <CardHeader><CardTitle>Watch folders</CardTitle>
        <CardDescription>
          Drop a video, or a folder of slides with caption.txt, into a watched server folder: it becomes a post and goes
          into the queue within a minute. Folders must be under IMPORT_ROOTS.
        </CardDescription></CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <ul className="flex flex-col gap-1" data-testid="watch-folders">
          {(list.data ?? []).map((w) => (
            <li key={w.id} className="flex flex-wrap items-center gap-2">
              <code className="text-xs">{w.path}</code>
              {w.auto_schedule && <Badge variant="primary">auto-queue</Badge>}
              <span className="text-xs text-muted">{w.last_scan_at ? `scanned ${formatDateTime(w.last_scan_at)}` : "not scanned yet"}</span>
              {w.last_error && <span className="text-danger">{w.last_error}</span>}
              <Button size="sm" variant="ghost" onClick={() => scan.mutate(w.id)}>Scan now</Button>
              <Button size="sm" variant="ghost" onClick={() => del.mutate(w.id)}>Remove</Button>
            </li>
          ))}
        </ul>
        {scan.data && <Alert tone="success">Imported {scan.data.imported.length}, queued {scan.data.scheduled}{scan.data.waiting ? `, ${scan.data.waiting} still copying` : ""}.</Alert>}
        <div className="flex gap-2">
          <Input aria-label="Folder path" placeholder="/data/inbox" value={path} onChange={(e) => setPath(e.target.value)} />
          <Button onClick={() => add.mutate()} disabled={!path || add.isPending}>Watch</Button>
        </div>
        {(add.error || scan.error) && <Alert tone="danger">{errText(add.error ?? scan.error)}</Alert>}
      </CardContent>
    </Card>
  );
}

function KillSwitchCard() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const status = useSystemStatus();
  const toggle = useMutation({
    mutationFn: (v: { scope: "workspace" | "global"; enabled: boolean }) =>
      v.scope === "global"
        ? api("/system/kill-switch", { method: "POST", body: { enabled: v.enabled } })
        : api(`/workspaces/${ws.data!.id}/kill-switch`, { method: "POST", body: { enabled: v.enabled } }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const g = status.data?.kill_switch.global.enabled ?? false;
  const w = status.data?.kill_switch.workspace ?? false;
  return (
    <Card>
      <CardHeader><CardTitle>Kill switch</CardTitle>
        <CardDescription>Stops all publishing immediately. Scheduled posts wait; nothing is lost.</CardDescription></CardHeader>
      <CardContent className="flex flex-wrap items-center gap-3">
        <Button variant={w ? "secondary" : "danger"} onClick={() => toggle.mutate({ scope: "workspace", enabled: !w })}>
          {w ? "Resume this workspace" : "Halt this workspace"}
        </Button>
        <Button variant={g ? "secondary" : "danger"} onClick={() => toggle.mutate({ scope: "global", enabled: !g })}>
          {g ? "Resume everything" : "Halt everything (global)"}
        </Button>
        {toggle.error && <Alert tone="danger">{errText(toggle.error)}</Alert>}
      </CardContent>
    </Card>
  );
}

function MembersCard() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const id = ws.data?.id;
  const members = useQuery({ queryKey: ["members", id], queryFn: () => api<Member[]>(`/workspaces/${id}/members`), enabled: !!id && ws.data?.role === "owner" });
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("editor");
  const add = useMutation({
    mutationFn: () => api(`/workspaces/${id}/members`, { method: "POST", body: { email, role } }),
    onSuccess: () => { setEmail(""); qc.invalidateQueries({ queryKey: ["members", id] }); },
  });
  const remove = useMutation({
    mutationFn: (uid: string) => api(`/workspaces/${id}/members/${uid}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["members", id] }),
  });
  if (ws.data?.role !== "owner") return null;
  return (
    <Card>
      <CardHeader><CardTitle>Members</CardTitle><CardDescription>Owner, Editor, Approver, Viewer.</CardDescription></CardHeader>
      <CardContent className="flex flex-col gap-3">
        <ul className="divide-y divide-border text-sm">
          {members.data?.map((m) => (
            <li key={m.user_id} className="flex items-center gap-3 py-2">
              <span className="flex-1">{m.email}</span>
              <Badge>{m.role}</Badge>
              {m.totp_enabled && <Badge variant="success">2FA</Badge>}
              <Button variant="ghost" size="sm" onClick={() => remove.mutate(m.user_id)}>Remove</Button>
            </li>
          ))}
        </ul>
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
          <Input className="w-64" type="email" placeholder="email@example.com" value={email} onChange={(e) => setEmail(e.target.value)} required />
          <Select className="w-36" value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role">
            <option value="editor">Editor</option><option value="approver">Approver</option>
            <option value="viewer">Viewer</option><option value="owner">Owner</option>
          </Select>
          <Button type="submit" disabled={add.isPending}>Add member</Button>
        </form>
        {(add.error || remove.error) && <Alert tone="danger">{errText(add.error ?? remove.error)}</Alert>}
      </CardContent>
    </Card>
  );
}

function TokensCard() {
  const qc = useQueryClient();
  const tokens = useQuery({ queryKey: ["tokens"], queryFn: () => api<Token[]>("/api-tokens") });
  const [name, setName] = useState("Claude agent");
  const [kind, setKind] = useState("agent");
  const [created, setCreated] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: () => api<Token & { token: string }>("/api-tokens", { method: "POST", body: { name, kind } }),
    onSuccess: (t) => { setCreated(t.token); qc.invalidateQueries({ queryKey: ["tokens"] }); },
  });
  const revoke = useMutation({
    mutationFn: (tid: string) => api(`/api-tokens/${tid}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["tokens"] }),
  });
  return (
    <Card>
      <CardHeader><CardTitle>API &amp; agent tokens</CardTitle>
        <CardDescription>Agent tokens let Claude run PostPilot through the MCP server at /mcp or the CLI.</CardDescription></CardHeader>
      <CardContent className="flex flex-col gap-3">
        {created && (
          <Alert tone="success">
            Copy this token now; it is shown once:{" "}
            <code data-testid="new-token" className="break-all font-mono">{created}</code>
          </Alert>
        )}
        <ul className="divide-y divide-border text-sm">
          {tokens.data?.filter((t) => !t.revoked_at).map((t) => (
            <li key={t.id} className="flex items-center gap-3 py-2">
              <span className="flex-1">{t.name} <span className="font-mono text-muted">pp_{t.prefix}_…</span></span>
              <Badge variant={t.kind === "agent" ? "primary" : "default"}>{t.kind}</Badge>
              <span className="text-muted">{t.last_used_at ? `used ${formatDateTime(t.last_used_at)}` : "never used"}</span>
              <Button variant="ghost" size="sm" onClick={() => revoke.mutate(t.id)}>Revoke</Button>
            </li>
          ))}
        </ul>
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
          <Input className="w-64" value={name} onChange={(e) => setName(e.target.value)} aria-label="Token name" required />
          <Select className="w-36" value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Token kind">
            <option value="agent">Agent</option><option value="personal">Personal</option>
          </Select>
          <Button type="submit" disabled={create.isPending}>Create token</Button>
        </form>
        {create.error && <Alert tone="danger">{errText(create.error)}</Alert>}
      </CardContent>
    </Card>
  );
}

function SessionsCard() {
  const qc = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: () => api<SessionRow[]>("/auth/sessions") });
  const revoke = useMutation({
    mutationFn: (sid: string) => api(`/auth/sessions/${sid}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["sessions"] }),
  });
  return (
    <Card>
      <CardHeader><CardTitle>Signed-in sessions</CardTitle></CardHeader>
      <CardContent>
        <ul className="divide-y divide-border text-sm">
          {sessions.data?.map((s) => (
            <li key={s.id} className="flex items-center gap-3 py-2">
              <span className="flex-1 truncate">{s.user_agent ?? "Unknown device"} · {s.ip ?? "?"}</span>
              <span className="text-muted">{formatDateTime(s.last_seen_at ?? s.created_at)}</span>
              {s.current ? <Badge variant="primary">this device</Badge>
                : <Button variant="ghost" size="sm" onClick={() => revoke.mutate(s.id)}>Sign out</Button>}
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

export default function SettingsPage() {
  return (
    <div className="flex max-w-4xl flex-col gap-6">
      <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
      <WorkspaceCard />
      <KillSwitchCard />
      <MediaCard />
      <WatchFoldersCard />
      <BrandVoiceCard />
      <LibraryCard />
      <NotificationsCard />
      <BufferImportCard />
      <SettingsTransferCard />
      <TokensCard />
      <MembersCard />
      <SessionsCard />
    </div>
  );
}
