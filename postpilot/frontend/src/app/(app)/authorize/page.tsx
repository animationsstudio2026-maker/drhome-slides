"use client";

// OAuth 2.1 consent for MCP clients such as claude.ai ("Add custom connector").
import { useMutation, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { api, ApiError } from "@/lib/api";

type Consent = { client_name: string; client_uri: string | null; redirect_host: string; workspace: string; user: string };

function Consent() {
  const q = useSearchParams();
  const params = {
    client_id: q.get("client_id") ?? "",
    redirect_uri: q.get("redirect_uri") ?? "",
    code_challenge: q.get("code_challenge") ?? "",
    code_challenge_method: q.get("code_challenge_method") ?? "S256",
    state: q.get("state"),
  };
  const info = useQuery({
    queryKey: ["consent", params.client_id, params.redirect_uri],
    queryFn: () => api<Consent>(`/oauth2/consent?${new URLSearchParams({ client_id: params.client_id, redirect_uri: params.redirect_uri })}`),
    enabled: !!params.client_id && !!params.redirect_uri,
    retry: false,
  });
  const decide = useMutation({
    mutationFn: (approve: boolean) => api<{ redirect_to: string }>("/oauth2/authorize", { method: "POST", body: { ...params, approve } }),
    onSuccess: (r) => window.location.assign(r.redirect_to),
  });
  if (q.get("response_type") && q.get("response_type") !== "code") {
    return <Alert tone="danger">Unsupported response_type.</Alert>;
  }
  if (info.error) return <Alert tone="danger">{info.error instanceof ApiError ? info.error.message : "Invalid request"}</Alert>;
  if (!info.data) return null;
  return (
    <Card className="mx-auto max-w-lg" data-testid="consent">
      <CardHeader>
        <CardTitle>Connect {info.data.client_name} to PostPilot?</CardTitle>
        <CardDescription>
          {info.data.client_name} ({info.data.redirect_host}) will be able to do what you can do in the
          workspace <strong>{info.data.workspace}</strong> as {info.data.user}: add content, schedule
          and post, read analytics. You can revoke it any time in Settings → API tokens.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex gap-2">
        <Button onClick={() => decide.mutate(true)} disabled={decide.isPending}>Allow</Button>
        <Button variant="secondary" onClick={() => decide.mutate(false)} disabled={decide.isPending}>Deny</Button>
        {decide.error && <Alert tone="danger">{decide.error instanceof ApiError ? decide.error.message : String(decide.error)}</Alert>}
      </CardContent>
    </Card>
  );
}

export default function AuthorizePage() {
  return (
    <Suspense fallback={null}>
      <Consent />
    </Suspense>
  );
}
