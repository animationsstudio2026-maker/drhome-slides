"use client";

import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { api, ApiError, type LoginResult } from "@/lib/api";

export function LoginForm({ onDone }: { onDone: (r: LoginResult) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [challenge, setChallenge] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      if (!challenge) {
        const r = await api<LoginResult>("/auth/login", { method: "POST", body: { email, password } });
        if (r.two_factor_required && r.challenge_token) setChallenge(r.challenge_token);
        else onDone(r);
      } else {
        const r = await api<LoginResult>("/auth/2fa/verify", {
          method: "POST",
          body: { challenge_token: challenge, code },
        });
        onDone(r);
      }
    } catch (err) {
      if (err instanceof ApiError && err.code === "challenge_expired") setChallenge(null);
      setError(err instanceof ApiError ? err.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{challenge ? "Two-factor code" : "Sign in"}</CardTitle>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="flex flex-col gap-4">
          {!challenge ? (
            <>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="email">Email</Label>
                <Input id="email" type="email" autoComplete="username" required value={email}
                  onChange={(e) => setEmail(e.target.value)} />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="password">Password</Label>
                <Input id="password" type="password" autoComplete="current-password" required
                  value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
            </>
          ) : (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="code">6-digit code or recovery code</Label>
              <Input id="code" inputMode="numeric" autoComplete="one-time-code" autoFocus required
                value={code} onChange={(e) => setCode(e.target.value)} />
            </div>
          )}
          {error && <Alert>{error}</Alert>}
          <Button type="submit" disabled={busy}>
            {busy ? "Checking…" : challenge ? "Verify" : "Sign in"}
          </Button>
          {!challenge && (
            <a href="/reset-password" className="text-center text-xs text-muted hover:underline">
              Forgot password?
            </a>
          )}
        </form>
      </CardContent>
    </Card>
  );
}
