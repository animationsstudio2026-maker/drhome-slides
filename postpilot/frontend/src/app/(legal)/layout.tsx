import Link from "next/link";

// Public pages (no sign-in): platform app reviews need terms and privacy URLs anyone can open.
export default function LegalLayout({ children }: LayoutProps<"/">) {
  return (
    <main className="mx-auto min-h-screen max-w-2xl p-6 leading-relaxed">
      <div className="mb-8 flex items-baseline justify-between">
        <Link href="/" className="text-2xl font-bold tracking-tight">
          PostPilot
        </Link>
        <nav className="space-x-4 text-sm text-muted">
          <Link href="/privacy">Privacy</Link>
          <Link href="/terms">Terms</Link>
        </nav>
      </div>
      <article className="space-y-4 text-sm">{children}</article>
    </main>
  );
}
