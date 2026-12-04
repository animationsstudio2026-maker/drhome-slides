import * as React from "react";
import { cn } from "@/lib/utils";

export function Alert({
  className,
  tone = "danger",
  ...props
}: React.HTMLAttributes<HTMLDivElement> & { tone?: "danger" | "warning" | "success" | "info" }) {
  const tones = {
    danger: "border-danger/30 bg-danger/10 text-danger",
    warning: "border-warning/30 bg-warning/10 text-warning",
    success: "border-success/30 bg-success/10 text-success",
    info: "border-primary/30 bg-primary/10 text-primary",
  };
  return (
    <div role="alert" className={cn("rounded-md border px-3 py-2 text-sm", tones[tone], className)} {...props} />
  );
}
