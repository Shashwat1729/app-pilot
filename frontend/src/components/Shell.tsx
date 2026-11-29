"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ReactNode, useState } from "react";
import { API_BASE, hasToken, setToken } from "@/lib/api";
import { useAsync } from "@/lib/hooks";
import { api, Json } from "@/lib/api";

const NAV = [
  ["/", "Home"],
  ["/assistant", "Assistant"],
  ["/skills", "Skills"],
  ["/learn", "Learn"],
  ["/executions", "Executions"],
  ["/applications", "Applications"],
  ["/discover", "Discover"],
  ["/analytics", "Analytics"],
  ["/settings", "Settings"],
] as const;

export default function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const [open, setOpen] = useState(false);
  const approvals = useAsync(() => api.get<{ items: Json[] }>("/approvals?status=PENDING"), [path], 15000);
  const pending = approvals.data?.items.length ?? 0;
  const authNeeded = approvals.error?.status === 401;
  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="border-b border-zinc-200 bg-white md:w-56 md:border-b-0 md:border-r dark:border-zinc-800 dark:bg-zinc-900">
        <div className="flex items-center justify-between px-4 py-3">
          <Link href="/" className="text-lg font-bold tracking-tight">
            AppPilot
          </Link>
          <button className="md:hidden rounded border px-2 py-1 text-sm" aria-label="Toggle menu" onClick={() => setOpen(!open)}>
            Menu
          </button>
        </div>
        <nav className={`${open ? "block" : "hidden"} px-2 pb-3 md:block`} aria-label="Main">
          {NAV.map(([href, label]) => {
            const active = href === "/" ? path === "/" : path.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                onClick={() => setOpen(false)}
                aria-current={active ? "page" : undefined}
                className={`mb-0.5 flex items-center justify-between rounded-md px-3 py-1.5 text-sm ${active ? "bg-indigo-50 font-medium text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300" : "hover:bg-zinc-100 dark:hover:bg-zinc-800"}`}
              >
                {label}
                {label === "Assistant" && pending > 0 && (
                  <span className="rounded-full bg-amber-500 px-1.5 text-xs text-white" title="Pending approvals">
                    {pending}
                  </span>
                )}
              </Link>
            );
          })}
        </nav>
      </aside>
      <main className="mx-auto w-full max-w-6xl flex-1 p-4 md:p-6">
        {approvals.error?.code === "unreachable" && (
          <div role="alert" className="mb-4 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
            Backend not reachable at <code>{API_BASE}</code>. Start it with <code>uv run python -m uvicorn apppilot.api.app:create_app --factory</code> in{" "}
            <code>backend/</code>.
          </div>
        )}
        {authNeeded && <TokenPrompt />}
        {children}
      </main>
    </div>
  );
}

function TokenPrompt() {
  const [v, setV] = useState("");
  return (
    <div className="mb-4 rounded-md border border-indigo-300 bg-indigo-50 p-3 text-sm dark:bg-indigo-950">
      <p className="mb-2">This server requires an API token{hasToken() ? " (the stored one was rejected)" : ""}.</p>
      <div className="flex gap-2">
        <input
          type="password"
          value={v}
          onChange={(e) => setV(e.target.value)}
          placeholder="Bearer token"
          className="flex-1 rounded border px-2 py-1 dark:bg-zinc-900"
          aria-label="API token"
        />
        <button
          className="rounded bg-indigo-600 px-3 py-1 text-white"
          onClick={() => {
            setToken(v);
            location.reload();
          }}
        >
          Save
        </button>
      </div>
    </div>
  );
}
