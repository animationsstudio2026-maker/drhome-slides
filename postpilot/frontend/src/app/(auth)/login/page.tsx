"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { LoginForm } from "@/components/login-form";

export default function LoginPage() {
  const router = useRouter();
  const qc = useQueryClient();
  return (
    <LoginForm
      onDone={(r) => {
        qc.invalidateQueries();
        const next = sessionStorage.getItem("pp_next");
        sessionStorage.removeItem("pp_next");
        const safe = next && next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/\\") ? next : "/";
        router.replace(r.two_factor_setup_required ? "/setup-2fa" : safe);
      }}
    />
  );
}
