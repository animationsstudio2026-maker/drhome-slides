export default function AuthLayout({ children }: LayoutProps<"/">) {
  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="w-full max-w-sm">
        <div className="mb-6 text-center">
          <div className="text-2xl font-bold tracking-tight">PostPilot</div>
          <p className="text-sm text-muted">TikTok · Instagram · YouTube Shorts on autopilot</p>
        </div>
        {children}
      </div>
    </main>
  );
}
