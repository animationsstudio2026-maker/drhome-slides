"use client";

import { useQuery } from "@tanstack/react-query";
import { api, type Me, type Workspace } from "@/lib/api";

export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/auth/me"), retry: false });
}

export function useWorkspace(enabled = true) {
  return useQuery({
    queryKey: ["workspace", "current"],
    queryFn: () => api<Workspace>("/workspaces/current"),
    enabled,
  });
}
