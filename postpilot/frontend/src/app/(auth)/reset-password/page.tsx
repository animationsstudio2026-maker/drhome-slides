"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";

function ResetInner() {
  const token = useSearchParams().get("token");
  const router = useRouter();
  const [value, setValue] = useState("");
  const [msg, setMsg] = useState<{ tone: "danger" | "success"; text: string } | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    try {
      if (token) {
        await api("/auth/password/reset", { method: "POST", body: { token, new_password: value } });
        router.replace("/login");
      } else {
        await api("/auth/password/forgot", { method: "POST", body: { email: value } });
        setMsg({ tone: "success", text: "If that account exists, a reset email is on its way." });
      }
    } catch (err) {
      setMsg({ tone: "danger", text: err instanceof ApiError ? err.message : "Something went wrong" });
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{token ? "Choose a new password" : "Reset your password"}</CardTitle>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="v">{token ? "New password" : "Email"}</Label>
            <Input id="v" type={token ? "password" : "email"} required value={value}
              onChange={(e) => setValue(e.target.value)} />
          </div>
          {msg && <Alert tone={msg.tone}>{msg.text}</Alert>}
          <Button type="submit">{token ? "Save password" : "Send reset link"}</Button>
        </form>
      </CardContent>
    </Card>
  );
}

export default function ResetPage() {
  return (
    <Suspense>
      <ResetInner />
    </Suspense>
  );
}
