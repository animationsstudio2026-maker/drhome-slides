"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Select, Textarea } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";
import { useWorkspace } from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

type Voice = { description?: string; audience?: string; tone?: string; do?: string; dont?: string; hashtags?: string[]; auto_captions?: boolean };

export function BrandVoiceCard() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const ai = useQuery({ queryKey: ["ai-status"], queryFn: () => api<{ configured: boolean }>("/ai/status") });
  const [v, setV] = useState<Voice | null>(null);
  const cur: Voice = v ?? ((ws.data?.brand_voice ?? {}) as Voice);
  const save = useMutation({
    mutationFn: () => api(`/workspaces/${ws.data!.id}`, { method: "PATCH", body: { brand_voice: cur } }),
    onSuccess: () => {
      setV(null);
      qc.invalidateQueries({ queryKey: ["workspace"] });
    },
  });
  if (!ws.data) return null;
  const field = (k: keyof Voice, label: string, ph: string) => (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={`bv-${k}`}>{label}</Label>
      <Textarea id={`bv-${k}`} rows={2} value={(cur[k] as string) ?? ""} placeholder={ph} onChange={(e) => setV({ ...cur, [k]: e.target.value })} />
    </div>
  );
  return (
    <Card>
      <CardHeader>
        <CardTitle>AI captions and brand voice</CardTitle>
        <CardDescription>
          {ai.data?.configured
            ? "Claude writes titles, captions and hashtags from your videos' frames, in this voice."
            : "Set ANTHROPIC_API_KEY in .env to turn on AI captions. Claude (through MCP) can still write captions without it."}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={cur.auto_captions ?? true} onChange={(e) => setV({ ...cur, auto_captions: e.target.checked })} />
          Autopilot: posts that arrive without captions get AI captions automatically
        </label>
        <div className="grid gap-3 md:grid-cols-2">
          {field("description", "What the brand is", "Personal finance tips for students")}
          {field("audience", "Audience", "18-25, first jobs, US")}
          {field("tone", "Tone", "Friendly, practical, no hype")}
          {field("do", "Always", "End with a question")}
          {field("dont", "Never", "Promise returns or use slang")}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="bv-tags">Brand hashtags</Label>
            <Input id="bv-tags" value={(cur.hashtags ?? []).join(" ")} placeholder="#mybrand" onChange={(e) => setV({ ...cur, hashtags: e.target.value.split(/[\s,]+/).map((t) => t.replace(/^#/, "")).filter(Boolean) })} />
          </div>
        </div>
        {save.error && <Alert tone="danger">{errText(save.error)}</Alert>}
        <div><Button onClick={() => save.mutate()} disabled={save.isPending || !v}>Save voice</Button></div>
      </CardContent>
    </Card>
  );
}

type Channel = { id: string; kind: string; name: string; target_hint: string; events: string[]; active: boolean; last_sent_at: string | null; last_error: string | null; secret: string | null };

export function NotificationsCard() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const owner = ws.data?.role === "owner";
  const chans = useQuery({ queryKey: ["channels"], queryFn: () => api<Channel[]>("/notification-channels"), enabled: owner });
  const events = useQuery({ queryKey: ["notify-events"], queryFn: () => api<Record<string, string>>("/notification-events") });
  const [form, setForm] = useState({ kind: "slack", name: "", target: "", events: [] as string[] });
  const [secret, setSecret] = useState<string | null>(null);
  const [tested, setTested] = useState<Record<string, string>>({});
  const inv = () => qc.invalidateQueries({ queryKey: ["channels"] });
  const add = useMutation({
    mutationFn: () => api<Channel>("/notification-channels", { method: "POST", body: form }),
    onSuccess: (c) => {
      setSecret(c.secret);
      setForm({ ...form, name: "", target: "" });
      inv();
    },
  });
  const del = useMutation({ mutationFn: (id: string) => api(`/notification-channels/${id}`, { method: "DELETE" }), onSuccess: inv });
  const toggle = useMutation({ mutationFn: (c: Channel) => api(`/notification-channels/${c.id}`, { method: "PATCH", body: { active: !c.active } }), onSuccess: inv });
  const test = useMutation({
    mutationFn: (id: string) => api<{ ok: boolean; error?: string }>(`/notification-channels/${id}/test`, { method: "POST" }),
    onSuccess: (r, id) => {
      setTested({ ...tested, [id]: r.ok ? "Sent ✓" : `Failed: ${r.error}` });
      inv();
    },
  });
  if (!owner) return null;
  const placeholder: Record<string, string> = {
    slack: "https://hooks.slack.com/services/…",
    discord: "https://discord.com/api/webhooks/…",
    email: "team@example.com",
    webhook: "https://your-server.example.com/postpilot",
  };
  return (
    <Card>
      <CardHeader>
        <CardTitle>Notifications</CardTitle>
        <CardDescription>Failures, approvals, short days and summaries to Slack, Discord, email or your own webhook (signed with HMAC-SHA256).</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <ul className="divide-y divide-border" data-testid="channels">
          {chans.data?.map((c) => (
            <li key={c.id} className="flex flex-wrap items-center gap-2 py-2">
              <Badge variant="primary">{c.kind}</Badge>
              <span className="font-medium">{c.name}</span>
              <span className="text-muted">{c.target_hint}</span>
              <span className="text-xs text-muted">{c.events.length ? c.events.join(", ") : "all events"}</span>
              {!c.active && <Badge>off</Badge>}
              {c.last_error && <Badge variant="danger" title={c.last_error}>error</Badge>}
              {c.last_sent_at && <span className="text-xs text-muted">last sent {formatDateTime(c.last_sent_at)}</span>}
              <span className="flex-1" />
              {tested[c.id] && <span className="text-xs">{tested[c.id]}</span>}
              <Button size="sm" variant="secondary" onClick={() => test.mutate(c.id)}>Send test</Button>
              <Button size="sm" variant="ghost" onClick={() => toggle.mutate(c)}>{c.active ? "Turn off" : "Turn on"}</Button>
              <Button size="sm" variant="ghost" onClick={() => del.mutate(c.id)}>Delete</Button>
            </li>
          ))}
        </ul>
        {secret && (
          <Alert tone="success">
            Signing secret (shown once; verify the X-PostPilot-Signature header with it): <code className="break-all">{secret}</code>
          </Alert>
        )}
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor="ch-kind">Type</Label>
            <Select id="ch-kind" className="w-32" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
              <option value="slack">Slack</option>
              <option value="discord">Discord</option>
              <option value="email">Email</option>
              <option value="webhook">Webhook</option>
            </Select>
          </div>
          <div className="flex flex-col gap-1"><Label htmlFor="ch-name">Name</Label><Input id="ch-name" className="w-40" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
          <div className="flex flex-1 flex-col gap-1"><Label htmlFor="ch-target">{form.kind === "email" ? "Address" : "URL"}</Label><Input id="ch-target" value={form.target} placeholder={placeholder[form.kind]} onChange={(e) => setForm({ ...form, target: e.target.value })} /></div>
          <Button size="sm" onClick={() => add.mutate()} disabled={!form.target || add.isPending}>Add channel</Button>
        </div>
        <div className="flex flex-wrap gap-3 text-xs">
          <span className="text-muted">Events (none = all):</span>
          {Object.entries(events.data ?? {}).map(([k, label]) => (
            <label key={k} className="flex items-center gap-1">
              <input type="checkbox" checked={form.events.includes(k)} onChange={(e) => setForm({ ...form, events: e.target.checked ? [...form.events, k] : form.events.filter((x) => x !== k) })} />
              {label}
            </label>
          ))}
        </div>
        {(add.error ?? test.error ?? del.error) && <Alert tone="danger">{errText(add.error ?? test.error ?? del.error)}</Alert>}
      </CardContent>
    </Card>
  );
}

type Template = { id: string; name: string; platform: string | null; body: string; first_comment: string | null };
type Group = { id: string; name: string; tags: string[] };

export function LibraryCard() {
  const qc = useQueryClient();
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => api<Template[]>("/caption-templates") });
  const groups = useQuery({ queryKey: ["hashtag-groups"], queryFn: () => api<Group[]>("/hashtag-groups") });
  const [t, setT] = useState({ name: "", platform: "", body: "" });
  const [g, setG] = useState({ name: "", tags: "" });
  const addT = useMutation({
    mutationFn: () => api("/caption-templates", { method: "POST", body: { name: t.name, platform: t.platform || null, body: t.body } }),
    onSuccess: () => { setT({ name: "", platform: "", body: "" }); qc.invalidateQueries({ queryKey: ["templates"] }); },
  });
  const addG = useMutation({
    mutationFn: () => api("/hashtag-groups", { method: "POST", body: { name: g.name, tags: g.tags.split(/[\s,]+/).filter(Boolean) } }),
    onSuccess: () => { setG({ name: "", tags: "" }); qc.invalidateQueries({ queryKey: ["hashtag-groups"] }); },
  });
  const delT = useMutation({ mutationFn: (id: string) => api(`/caption-templates/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["templates"] }) });
  const delG = useMutation({ mutationFn: (id: string) => api(`/hashtag-groups/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["hashtag-groups"] }) });
  const err = addT.error ?? addG.error ?? delT.error ?? delG.error;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Caption templates and hashtag groups</CardTitle>
        <CardDescription>Insert them from Compose. Templates can use {"{title}"}.</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-6 text-sm md:grid-cols-2">
        <div className="flex flex-col gap-2">
          <ul className="divide-y divide-border" data-testid="templates">
            {templates.data?.map((x) => (
              <li key={x.id} className="flex items-center gap-2 py-1">
                <span className="font-medium">{x.name}</span>
                {x.platform && <Badge>{x.platform}</Badge>}
                <span className="flex-1 truncate text-muted">{x.body}</span>
                <Button size="sm" variant="ghost" onClick={() => delT.mutate(x.id)}>Delete</Button>
              </li>
            ))}
          </ul>
          <Input aria-label="Template name" placeholder="Template name" value={t.name} onChange={(e) => setT({ ...t, name: e.target.value })} />
          <Select aria-label="Template platform" value={t.platform} onChange={(e) => setT({ ...t, platform: e.target.value })}>
            <option value="">All platforms</option>
            <option value="youtube">YouTube</option>
            <option value="instagram">Instagram</option>
            <option value="tiktok">TikTok</option>
          </Select>
          <Textarea aria-label="Template text" rows={3} placeholder={"{title}\n\nSave this for later!"} value={t.body} onChange={(e) => setT({ ...t, body: e.target.value })} />
          <div><Button size="sm" onClick={() => addT.mutate()} disabled={!t.name}>Add template</Button></div>
        </div>
        <div className="flex flex-col gap-2">
          <ul className="divide-y divide-border" data-testid="hashtag-groups">
            {groups.data?.map((x) => (
              <li key={x.id} className="flex items-center gap-2 py-1">
                <span className="font-medium">{x.name}</span>
                <span className="flex-1 truncate text-muted">{x.tags.map((s) => `#${s}`).join(" ")}</span>
                <Button size="sm" variant="ghost" onClick={() => delG.mutate(x.id)}>Delete</Button>
              </li>
            ))}
          </ul>
          <Input aria-label="Group name" placeholder="Group name" value={g.name} onChange={(e) => setG({ ...g, name: e.target.value })} />
          <Input aria-label="Group hashtags" placeholder="#money #budgeting #savings" value={g.tags} onChange={(e) => setG({ ...g, tags: e.target.value })} />
          <div><Button size="sm" onClick={() => addG.mutate()} disabled={!g.name}>Add group</Button></div>
        </div>
        {err && <Alert tone="danger" className="md:col-span-2">{errText(err)}</Alert>}
      </CardContent>
    </Card>
  );
}
