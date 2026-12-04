"use client";

import { useSystemStatus } from "@/components/app-shell";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useWorkspace } from "@/lib/hooks";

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
    </div>
  );
}
