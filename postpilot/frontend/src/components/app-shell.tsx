"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { LogOut, Power } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/input";
import { api, ApiError, getWorkspaceId, setWorkspaceId } from "@/lib/api";
import { useMe } from "@/lib/hooks";
import { NAV } from "@/lib/nav";
import { cn } from "@/lib/utils";

type SystemStatus = {
  mode: "dry_run" | "live";
  kill_switch: { global: { enabled: boolean }; workspace: boolean };
  workspace: { id: string; name: string; timezone: string };
};

export function useSystemStatus(enabled = true) {
  return useQuery({
    queryKey: ["system", "status"],
    queryFn: () => api<SystemStatus>("/system/status"),
    enabled,
    refetchInterval: 30_000,
  });
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const qc = useQueryClient();
  const me = useMe();
  const ready = me.isSuccess && !me.data.two_factor_setup_required;
  const status = useSystemStatus(ready);

  useEffect(() => {
    if (me.error instanceof ApiError && me.error.status === 401) {
      // Come back here after signing in (e.g. the OAuth consent page for claude.ai).
      sessionStorage.setItem("pp_next", window.location.pathname + window.location.search);
      router.replace("/login");
    }
    else if (me.data?.two_factor_setup_required) router.replace("/setup-2fa");
    else if (me.data && !getWorkspaceId() && me.data.memberships[0])
      setWorkspaceId(me.data.memberships[0].workspace_id);
  }, [me.data, me.error, router]);

  const halted = status.data?.kill_switch.global.enabled || status.data?.kill_switch.workspace;

  async function logout() {
    await api("/auth/logout", { method: "POST" }).catch(() => undefined);
    setWorkspaceId(null);
    qc.clear();
    router.replace("/login");
  }

  // Children always render (keeps Next's instant-navigation validation happy); until the session
  // is confirmed the shell is invisible and an overlay shows. API calls made meanwhile just 401.
  return (
    <>
    {!ready && (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-background text-sm text-muted">
        Loading…
      </div>
    )}
    <div className={cn("flex min-h-screen", !ready && "invisible")} aria-busy={!ready}>
      <aside className="hidden w-56 shrink-0 flex-col border-r border-border bg-card md:flex">
        <div className="px-5 py-5 text-lg font-bold tracking-tight">PostPilot</div>
        <nav className="flex flex-col gap-0.5 px-3">
          {NAV.map(({ href, label, icon: Icon }) => {
            const active = href === "/" ? pathname === "/" : pathname.startsWith(href);
            return (
              <Link key={href} href={href}
                className={cn("flex items-center gap-2.5 rounded-md px-3 py-2 text-sm",
                  active ? "bg-primary/10 font-medium text-primary" : "hover:bg-foreground/5")}>
                <Icon className="h-4 w-4" />
                {label}
              </Link>
            );
          })}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-3 border-b border-border bg-card px-5 py-3">
          {me.data && me.data.memberships.length > 1 && (
            <Select aria-label="Workspace" className="w-48" value={getWorkspaceId() ?? ""}
              onChange={(e) => { setWorkspaceId(e.target.value); qc.invalidateQueries(); }}>
              {me.data.memberships.map((m) => (
                <option key={m.workspace_id} value={m.workspace_id}>{m.workspace_name}</option>
              ))}
            </Select>
          )}
          {status.data && (
            <Badge variant={status.data.mode === "live" ? "success" : "warning"} data-testid="mode-badge">
              {status.data.mode === "live" ? "LIVE" : "DRY-RUN"}
            </Badge>
          )}
          {halted && (
            <Badge variant="danger"><Power className="mr-1 h-3 w-3" />Kill switch on</Badge>
          )}
          <div className="ml-auto flex items-center gap-3 text-sm text-muted">
            <span className="hidden sm:inline">{me.data?.email}</span>
            <Button variant="ghost" size="sm" onClick={logout}><LogOut className="h-4 w-4" />Sign out</Button>
          </div>
        </header>
        <main className="flex-1 p-5 md:p-8">{children}</main>
      </div>
    </div>
    </>
  );
}
