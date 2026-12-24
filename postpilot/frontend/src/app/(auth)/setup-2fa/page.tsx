"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { QRCodeSVG } from "qrcode.react";
import { useEffect, useRef, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";

type Setup = { secret: string; otpauth_uri: string };

export default function SetupTwoFactorPage() {
  const router = useRouter();
  const qc = useQueryClient();
  const [setup, setSetup] = useState<Setup | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    api<Setup>("/auth/2fa/setup", { method: "POST" })
      .then(setSetup)
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) router.replace("/login");
        else setError(err instanceof ApiError ? err.message : "Could not start setup");
      });
  }, [router]);

  async function enable(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const r = await api<{ recovery_codes: string[] }>("/auth/2fa/enable", {
        method: "POST",
        body: { code },
      });
      setCodes(r.recovery_codes);
      qc.invalidateQueries();
    } catch (err) {
      setError(err instanceof ApiError ? `${err.message}${err.hint ? ` — ${err.hint}` : ""}` : "Failed");
    }
  }

  if (codes) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>Save your recovery codes</CardTitle>
          <CardDescription>Each works once if you lose your phone. They won&apos;t be shown again.</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <pre data-testid="recovery-codes" className="grid grid-cols-2 gap-1 rounded-md bg-foreground/5 p-3 font-mono text-sm">
            {codes.map((c) => (
              <span key={c}>{c}</span>
            ))}
          </pre>
          <Button onClick={() => router.replace("/")}>I saved them — continue</Button>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Turn on two-factor sign-in</CardTitle>
        <CardDescription>Scan with Google Authenticator, 1Password, Authy or similar.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {setup && (
          <>
            <div className="flex justify-center rounded-md bg-white p-3">
              <QRCodeSVG value={setup.otpauth_uri} size={176} />
            </div>
            <p className="break-all text-center font-mono text-xs text-muted" data-testid="totp-secret">
              {setup.secret}
            </p>
          </>
        )}
        <form onSubmit={enable} className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="code">Code from the app</Label>
            <Input id="code" inputMode="numeric" required value={code} onChange={(e) => setCode(e.target.value)} />
          </div>
          {error && <Alert>{error}</Alert>}
          <Button type="submit" disabled={!setup}>Turn on 2FA</Button>
        </form>
      </CardContent>
    </Card>
  );
}
