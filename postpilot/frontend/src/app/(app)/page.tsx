"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useSystemStatus } from "@/components/app-shell";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { useWorkspace } from "@/lib/hooks";
import { cn } from "@/lib/utils";

type DayCount = { account_id: string; platform: string; handle: string; day: string; planned: number; minimum: number; short: number };

function WeekCoverage() {
  const cov = useQuery({ queryKey: ["coverage", 7], queryFn: () => api<DayCount[]>("/coverage?days=7") });
  const rows = new Map<string, { label: string; days: DayCount[] }>();
  for (const d of cov.data ?? []) {
    const r = rows.get(d.account_id) ?? { label: `${d.platform} · @${d.handle}`, days: [] };
    r.days.push(d);
    rows.set(d.account_id, r);
  }
  const days = [...new Set((cov.data ?? []).map((d) => d.day))].sort();
  const short = (cov.data ?? []).filter((d) => d.short).length;
  return (
    <Card>
      <CardHeader>
        <CardDescription>Next 7 days vs. daily minimum</CardDescription>
        <CardTitle>{short ? `${short} short account-day(s)` : rows.size ? "Every day covered" : "No accounts yet"}</CardTitle>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <table className="text-sm" data-testid="week-coverage">
          <thead>
            <tr>
              <th />
              {days.map((d) => (
                <th key={d} className="px-2 text-xs font-normal text-muted">
                  {new Date(`${d}T12:00:00Z`).toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" })}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {[...rows.entries()].map(([id, r]) => (
              <tr key={id}>
                <td className="pr-3 text-muted">{r.label}</td>
                {days.map((day) => {
                  const c = r.days.find((x) => x.day === day);
                  return (
                    <td key={day} className="px-2 text-center tabular-nums">
                      {c && <span className={cn(c.short ? "text-danger" : "text-success")}>{c.planned}/{c.minimum}</span>}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        {short > 0 && (
          <p className="mt-2 text-xs text-muted">
            Add content, or fill from the backlog on the <Link className="text-primary underline" href="/queue">Queue</Link> page.
          </p>
        )}
      </CardContent>
    </Card>
  );
}

export default function DashboardPage() {
  const ws = useWorkspace();
  const status = useSystemStatus();
  const min = (ws.data?.guardrails?.daily_minimum ?? {}) as Record<string, number>;
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Dashboard</h1>
        <p className="text-sm text-muted">{ws.data?.name} · {ws.data?.timezone}</p>
      </div>
      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardHeader>
            <CardDescription>Mode</CardDescription>
            <CardTitle>{status.data?.mode === "live" ? "Live publishing" : "Dry-run (safe)"}</CardTitle>
          </CardHeader>
          <CardContent className="text-sm text-muted">
            {status.data?.mode === "live"
              ? "Accounts in live mode post for real."
              : "Nothing is posted for real until you switch to live."}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardDescription>Daily minimum per platform</CardDescription>
            <CardTitle>
              {Object.keys(min).length
                ? Object.entries(min).map(([p, n]) => `${n}× ${p}`).join(" · ")
                : "—"}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-sm text-muted">Short days are filled or flagged automatically.</CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardDescription>Kill switch</CardDescription>
            <CardTitle>
              {status.data?.kill_switch.global.enabled || status.data?.kill_switch.workspace ? (
                <Badge variant="danger">ON — publishing halted</Badge>
              ) : (
                <Badge variant="success">Off</Badge>
              )}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-sm text-muted">Toggle it in Settings.</CardContent>
        </Card>
      </div>
      <WeekCoverage />
    </div>
  );
}
