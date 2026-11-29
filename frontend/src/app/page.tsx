"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, ErrorBox, PageTitle, Stat, StateBadge } from "@/components/ui";
import { api, ApiError, fmtMs, fmtPct, Json, Task } from "@/lib/api";
import { useAsync } from "@/lib/hooks";

export default function Home() {
  const a = useAsync(() => api.get<Json>("/analytics/summary"), [], 5000);
  const recent = useAsync(() => api.get<{ items: Task[] }>("/tasks?limit=5"), [], 5000);
  const ready = useAsync(() => fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000"}/health/ready`).then((r) => r.json()), []);
  const provs = useAsync(() => api.get<{ items: { name: string; kind: string; status: string }[] }>("/providers"), []);
  const moss = (provs.data?.items ?? []).filter((p) => p.name === "moss");
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const bootstrap = async () => {
    setErr(null);
    setMsg(null);
    try {
      const r = await api.post<Json>("/demo/bootstrap");
      setMsg(
        r.status === "already_present"
          ? "Demo skill is already loaded."
          : `Demo skill recorded in a real browser, validated on unseen records${r.activated ? " and activated" : " (validation did not pass — see Skills)"}.`,
      );
      await a.reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  const d = a.data;
  return (
    <>
      <PageTitle
        title="Teach once. Run safely. Verify independently."
        sub="AppPilot learns software procedures from a demonstration, tests them, and only then lets an agent use them."
      />
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Tasks" value={d?.tasks_total ?? "—"} />
        <Stat label="Verified success rate" value={fmtPct(d?.verified_success_rate)} sub="independent checks, not agent claims" />
        <Stat label="Avg duration" value={fmtMs(d?.avg_duration_ms)} />
        <Stat label="Pending approvals" value={d?.pending_approvals ?? "—"} />
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Get started">
          <ol className="list-decimal space-y-2 pl-5 text-sm">
            <li>
              <Link className="text-indigo-600" href="/learn">
                Learn
              </Link>{" "}
              — demonstrate a task in the browser (or script a guided demonstration).
            </li>
            <li>
              <Link className="text-indigo-600" href="/skills">
                Skills
              </Link>{" "}
              — review the extracted steps, run validation, approve.
            </li>
            <li>
              <Link className="text-indigo-600" href="/assistant">
                Assistant
              </Link>{" "}
              — ask in plain language; see the match, the plan and the verification.
            </li>
          </ol>
          <div className="mt-4 border-t border-zinc-200 pt-3 dark:border-zinc-800">
            <p className="mb-2 text-xs text-zinc-500">
              No application of your own yet? Run the real pipeline once on the bundled Mini CRM (records a demonstration in Chromium, extracts, validates on
              unseen records).
            </p>
            <Button variant="ghost" onClick={bootstrap}>
              Load demo skill
            </Button>
            {msg && (
              <p className="mt-2 text-sm text-emerald-700" role="status">
                {msg}
              </p>
            )}
            <div className="mt-2">
              <ErrorBox error={err} />
            </div>
          </div>
        </Card>
        <Card title="System">
          <dl className="space-y-1 text-sm">
            <div className="flex justify-between">
              <dt>Backend</dt>
              <dd>{ready.data?.status === "ready" ? <Badge tone="green">ready</Badge> : <Badge tone="red">unreachable</Badge>}</dd>
            </div>
            <div className="flex justify-between">
              <dt>Execution provider</dt>
              <dd>{ready.data?.execution_provider ?? "—"}</dd>
            </div>
            <div className="flex justify-between">
              <dt>Auth mode</dt>
              <dd>{ready.data?.auth_mode ?? "—"}</dd>
            </div>
            <div className="flex justify-between">
              <dt>Moss</dt>
              <dd>
                {moss.length ? (
                  moss.map((p, i) => (
                    <Badge key={i} tone={p.status === "configured" ? "green" : "amber"}>
                      {p.kind}: {p.status === "configured" ? "configured" : "not configured"}
                    </Badge>
                  ))
                ) : (
                  <Badge tone="amber">not configured</Badge>
                )}
              </dd>
            </div>
          </dl>
        </Card>
        <Card title="Recent tasks" className="md:col-span-2">
          {recent.data?.items.length === 0 && <p className="text-sm text-zinc-500">Nothing has run yet.</p>}
          <ul className="space-y-1 text-sm">
            {recent.data?.items.map((t) => (
              <li key={t.id} className="flex items-center gap-2">
                <StateBadge state={t.state} />
                <Link className="truncate text-indigo-600" href={`/executions?task=${t.id}`}>
                  {t.request}
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </>
  );
}
