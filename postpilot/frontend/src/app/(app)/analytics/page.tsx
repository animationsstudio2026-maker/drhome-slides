"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Select } from "@/components/ui/input";
import { api, apiBlob, ApiError } from "@/lib/api";

type Totals = { posts: number; views: number; likes: number; comments: number; shares: number; saves: number; engagement: number | null; avg_views: number };
type Overview = { days: number; totals: Totals; change: Record<string, number | null>; daily: { day: string; posts: number; views: number }[]; simulated: boolean };
type TopPost = { publication_id: string; platform: string; account: string; title: string | null; local: string; url: string | null; generation: number; views: number | null; likes: number | null; engagement: number | null };
type BestTimes = { enough: boolean; posts: number; need: number; message?: string; heatmap?: (number | null)[][]; counts?: number[][]; best?: { label: string; score: number; posts: number }[]; timezone: string };
type PlatformRow = Totals & { platform: string };
type Rule = { id: string; name: string; platforms: string[]; metric: string; min_percentile: number; maturity_days: number; cooldown_days: number; max_recycles: number | null; only_marked: boolean; active: boolean };
type Evergreen = { fill: boolean; rules: Rule[] };

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const fmt = (n: number | null | undefined) => (n == null ? "—" : n.toLocaleString("en-US"));
const pct = (n: number | null | undefined) => (n == null ? "—" : `${(n * 100).toFixed(1)}%`);

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

function Stat({ label, value, change }: { label: string; value: string; change?: number | null }) {
  return (
    <Card>
      <CardHeader>
        <CardDescription>{label}</CardDescription>
        <CardTitle className="text-2xl tabular-nums">{value}</CardTitle>
        {change != null && (
          <span className="text-xs text-muted">
            {change >= 0 ? "▲" : "▼"} {Math.abs(change * 100).toFixed(0)}% vs previous period
          </span>
        )}
      </CardHeader>
    </Card>
  );
}

// Single series: no legend, the title names it. Hover shows the exact day and numbers.
function DailyViews({ daily }: { daily: Overview["daily"] }) {
  const [hover, setHover] = useState<number | null>(null);
  const max = Math.max(1, ...daily.map((d) => d.views));
  const h = hover == null ? null : daily[hover];
  return (
    <div className="flex flex-col gap-2">
      <div className="h-5 text-xs text-muted" aria-live="polite">
        {h ? `${h.day}: ${fmt(h.views)} views from ${h.posts} post(s) published that day` : "Hover a bar for details"}
      </div>
      <div className="flex h-40 items-end gap-[2px] border-b border-border" role="img" aria-label="Views by publish day" data-testid="daily-views">
        {daily.map((d, i) => (
          <div
            key={d.day}
            className="flex h-full flex-1 items-end"
            onMouseEnter={() => setHover(i)}
            onMouseLeave={() => setHover(null)}
          >
            <div
              className="w-full rounded-t-[4px] bg-primary"
              style={{ height: `${(d.views / max) * 100}%`, opacity: hover == null || hover === i ? 1 : 0.55, minHeight: d.views ? 2 : 0 }}
            />
          </div>
        ))}
      </div>
      <div className="flex justify-between text-xs text-muted">
        <span>{daily[0]?.day}</span>
        <span>{daily[daily.length - 1]?.day}</span>
      </div>
    </div>
  );
}

// Sequential, one hue light -> dark (primary at rising opacity); empty cells stay surface.
function Heatmap({ bt }: { bt: BestTimes }) {
  const [hover, setHover] = useState<string | null>(null);
  const [table, setTable] = useState(false);
  const heat = bt.heatmap ?? [];
  const max = Math.max(1, ...heat.flat().map((v) => v ?? 0));
  if (table) {
    return (
      <div className="flex flex-col gap-2">
        <Button size="sm" variant="ghost" className="self-start" onClick={() => setTable(false)}>Show heatmap</Button>
        <table className="text-sm">
          <thead><tr><th className="pr-3 text-left">Time</th><th className="pr-3 text-right">Score</th><th className="text-right">Posts</th></tr></thead>
          <tbody>
            {heat.flatMap((row, wd) => row.map((v, hr) => (v == null ? null : (
              <tr key={`${wd}-${hr}`}><td className="pr-3">{DAYS[wd]} {String(hr).padStart(2, "0")}:00</td><td className="pr-3 text-right tabular-nums">{v.toFixed(2)}×</td><td className="text-right tabular-nums">{bt.counts?.[wd][hr]}</td></tr>
            ))))}
          </tbody>
        </table>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2 overflow-x-auto" data-testid="heatmap">
      <div className="flex items-center gap-3 text-xs text-muted">
        <span className="h-5" aria-live="polite">{hover ?? `Times in ${bt.timezone}. 1.0× = the account's usual performance.`}</span>
        <Button size="sm" variant="ghost" onClick={() => setTable(true)}>Show as table</Button>
      </div>
      <div className="grid gap-[2px]" style={{ gridTemplateColumns: "2.5rem repeat(24, minmax(14px, 1fr))" }}>
        <span />
        {Array.from({ length: 24 }, (_, hr) => (
          <span key={hr} className="text-center text-[10px] text-muted">{hr % 3 === 0 ? hr : ""}</span>
        ))}
        {heat.map((row, wd) => [
          <span key={`l${wd}`} className="text-xs text-muted">{DAYS[wd]}</span>,
          ...row.map((v, hr) => (
            <div
              key={`${wd}-${hr}`}
              className="h-5 rounded-[3px] border border-border"
              style={v == null ? undefined : { background: `color-mix(in oklab, var(--primary) ${Math.round(15 + (v / max) * 85)}%, var(--card))` }}
              onMouseEnter={() => setHover(v == null ? `${DAYS[wd]} ${hr}:00 — no posts` : `${DAYS[wd]} ${String(hr).padStart(2, "0")}:00 — ${v.toFixed(2)}× from ${bt.counts?.[wd][hr]} post(s)`)}
              onMouseLeave={() => setHover(null)}
            />
          )),
        ])}
      </div>
      <div className="flex items-center gap-2 text-xs text-muted">
        <span>lower</span>
        {[15, 40, 65, 90].map((p) => (
          <span key={p} className="h-3 w-6 rounded-[3px]" style={{ background: `color-mix(in oklab, var(--primary) ${p}%, var(--card))` }} />
        ))}
        <span>higher</span>
      </div>
    </div>
  );
}

function EvergreenCard() {
  const qc = useQueryClient();
  const eg = useQuery({ queryKey: ["evergreen"], queryFn: () => api<Evergreen>("/evergreen") });
  const [form, setForm] = useState({ name: "Top performers", top: "20", cooldown: "60", max: "3" });
  const inv = () => qc.invalidateQueries({ queryKey: ["evergreen"] });
  const toggle = useMutation({ mutationFn: (fill: boolean) => api("/evergreen", { method: "PUT", body: { fill } }), onSuccess: inv });
  const add = useMutation({
    mutationFn: () =>
      api("/evergreen-rules", {
        method: "POST",
        body: { name: form.name, min_percentile: 100 - Number(form.top), cooldown_days: Number(form.cooldown), max_recycles: form.max ? Number(form.max) : null },
      }),
    onSuccess: inv,
  });
  const patch = useMutation({ mutationFn: (v: { id: string; active: boolean }) => api(`/evergreen-rules/${v.id}`, { method: "PATCH", body: { active: v.active } }), onSuccess: inv });
  const del = useMutation({ mutationFn: (id: string) => api(`/evergreen-rules/${id}`, { method: "DELETE" }), onSuccess: inv });
  const err = toggle.error ?? add.error ?? patch.error ?? del.error;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Evergreen reposting</CardTitle>
        <CardDescription>
          When a day is short of its minimum and the backlog is empty, repost proven posts after a cooldown.
          Media is reposted unchanged; keep cooldowns long so it doesn&apos;t read as duplicate content.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={eg.data?.fill ?? false} onChange={(e) => toggle.mutate(e.target.checked)} />
          Fill short days from evergreen posts
        </label>
        <ul className="divide-y divide-border" data-testid="evergreen-rules">
          {eg.data?.rules.map((r) => (
            <li key={r.id} className="flex flex-wrap items-center gap-2 py-2">
              <span className="font-medium">{r.name}</span>
              <span className="text-muted">
                top {100 - r.min_percentile}% by {r.metric} · {r.platforms.length ? r.platforms.join(", ") : "all platforms"} · after {r.maturity_days} d · every {r.cooldown_days}+ d · {r.max_recycles ?? "∞"}× max
              </span>
              {!r.active && <Badge>off</Badge>}
              <Button size="sm" variant="ghost" onClick={() => patch.mutate({ id: r.id, active: !r.active })}>{r.active ? "Turn off" : "Turn on"}</Button>
              <Button size="sm" variant="ghost" onClick={() => del.mutate(r.id)}>Delete</Button>
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1"><Label htmlFor="eg-name">Rule name</Label><Input id="eg-name" className="w-44" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
          <div className="flex flex-col gap-1"><Label htmlFor="eg-top">Top %</Label><Input id="eg-top" className="w-20" type="number" min={1} max={100} value={form.top} onChange={(e) => setForm({ ...form, top: e.target.value })} /></div>
          <div className="flex flex-col gap-1"><Label htmlFor="eg-cool">Cooldown (days)</Label><Input id="eg-cool" className="w-24" type="number" min={7} value={form.cooldown} onChange={(e) => setForm({ ...form, cooldown: e.target.value })} /></div>
          <div className="flex flex-col gap-1"><Label htmlFor="eg-max">Max reposts</Label><Input id="eg-max" className="w-20" type="number" min={1} value={form.max} onChange={(e) => setForm({ ...form, max: e.target.value })} /></div>
          <Button size="sm" onClick={() => add.mutate()} disabled={add.isPending}>Add rule</Button>
        </div>
        {err && <Alert tone="danger">{errText(err)}</Alert>}
      </CardContent>
    </Card>
  );
}

export default function AnalyticsPage() {
  const [days, setDays] = useState(28);
  const [platform, setPlatform] = useState("");
  const q = `days=${days}${platform ? `&platform=${platform}` : ""}`;
  const ov = useQuery({ queryKey: ["an-ov", q], queryFn: () => api<Overview>(`/analytics/overview?${q}`) });
  const top = useQuery({ queryKey: ["an-top", q], queryFn: () => api<{ posts: TopPost[] }>(`/analytics/posts?${q}&limit=10`) });
  const pf = useQuery({ queryKey: ["an-pf", days], queryFn: () => api<{ platforms: PlatformRow[] }>(`/analytics/platforms?days=${days}`) });
  const bt = useQuery({ queryKey: ["an-bt", platform], queryFn: () => api<BestTimes>(`/analytics/best-times${platform ? `?platform=${platform}` : ""}`) });
  const exportCsv = async () => {
    const blob = await apiBlob(`/analytics/export.csv?days=${Math.max(days, 90)}`);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "postpilot-analytics.csv";
    a.click();
    URL.revokeObjectURL(a.href);
  };
  const t = ov.data?.totals;
  return (
    <div className="flex flex-col gap-6">
      {/* Filters in one row above the charts */}
      <div className="flex flex-wrap items-end gap-3">
        <h1 className="mr-auto text-xl font-semibold">Analytics</h1>
        <div className="flex flex-col gap-1">
          <Label htmlFor="an-days">Period</Label>
          <Select id="an-days" className="w-36" value={String(days)} onChange={(e) => setDays(Number(e.target.value))}>
            <option value="7">Last 7 days</option>
            <option value="28">Last 28 days</option>
            <option value="90">Last 90 days</option>
            <option value="365">Last year</option>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="an-platform">Platform</Label>
          <Select id="an-platform" className="w-36" value={platform} onChange={(e) => setPlatform(e.target.value)}>
            <option value="">All</option>
            <option value="youtube">YouTube</option>
            <option value="instagram">Instagram</option>
            <option value="tiktok">TikTok</option>
          </Select>
        </div>
        <Button size="sm" variant="secondary" onClick={exportCsv}>Export CSV</Button>
      </div>
      {ov.data?.simulated && (
        <Alert tone="info">These are simulated numbers from dry-run posts. Real numbers replace them once accounts post live.</Alert>
      )}
      {ov.error && <Alert tone="danger">{errText(ov.error)}</Alert>}
      <div className="grid gap-3 md:grid-cols-4" data-testid="totals">
        <Stat label="Posts" value={fmt(t?.posts)} change={ov.data?.change.posts} />
        <Stat label="Views" value={fmt(t?.views)} change={ov.data?.change.views} />
        <Stat label="Likes" value={fmt(t?.likes)} change={ov.data?.change.likes} />
        <Stat label="Engagement rate" value={pct(t?.engagement)} />
      </div>
      <Card>
        <CardHeader>
          <CardTitle>Views by publish day</CardTitle>
          <CardDescription>Latest reading of each post, grouped by the day it went out.</CardDescription>
        </CardHeader>
        <CardContent>{ov.data && <DailyViews daily={ov.data.daily} />}</CardContent>
      </Card>
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader><CardTitle>Top posts</CardTitle></CardHeader>
          <CardContent className="overflow-x-auto">
            {top.data?.posts.length === 0 && <p className="text-sm text-muted">Nothing published in this period yet.</p>}
            <table className="w-full text-sm" data-testid="top-posts">
              <tbody>
                {top.data?.posts.map((p) => (
                  <tr key={p.publication_id} className="border-b border-border last:border-0">
                    <td className="py-2 pr-2">
                      <div className="font-medium">{p.url ? <a className="underline" href={p.url} target="_blank" rel="noreferrer">{p.title ?? "(untitled)"}</a> : (p.title ?? "(untitled)")}</div>
                      <div className="text-xs text-muted">{p.platform} · @{p.account} · {p.local}{p.generation ? ` · repost ${p.generation}` : ""}</div>
                    </td>
                    <td className="py-2 pr-2 text-right tabular-nums">{fmt(p.views)}<div className="text-xs text-muted">views</div></td>
                    <td className="py-2 text-right tabular-nums">{pct(p.engagement)}<div className="text-xs text-muted">eng.</div></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle>By platform</CardTitle></CardHeader>
          <CardContent className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-muted">
                <tr><th className="text-left font-normal">Platform</th><th className="text-right font-normal">Posts</th><th className="text-right font-normal">Views</th><th className="text-right font-normal">Avg views</th><th className="text-right font-normal">Engagement</th></tr>
              </thead>
              <tbody>
                {pf.data?.platforms.map((p) => (
                  <tr key={p.platform}>
                    <td className="py-1">{p.platform}</td>
                    <td className="text-right tabular-nums">{fmt(p.posts)}</td>
                    <td className="text-right tabular-nums">{fmt(p.views)}</td>
                    <td className="text-right tabular-nums">{fmt(p.avg_views)}</td>
                    <td className="text-right tabular-nums">{pct(p.engagement)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      </div>
      <Card>
        <CardHeader>
          <CardTitle>Best times to post</CardTitle>
          <CardDescription>
            {bt.data?.enough
              ? `From ${bt.data.posts} posts at least a week old. Best: ${bt.data.best?.map((b) => b.label).join(", ") || "—"}`
              : bt.data?.message}
          </CardDescription>
        </CardHeader>
        <CardContent>{bt.data?.enough && <Heatmap bt={bt.data} />}</CardContent>
      </Card>
      <EvergreenCard />
    </div>
  );
}
