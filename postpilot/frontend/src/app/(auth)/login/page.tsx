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
        router.replace(r.two_factor_setup_required ? "/setup-2fa" : "/");
      }}
    />
  );
}
