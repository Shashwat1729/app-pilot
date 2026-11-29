"use client";
import { Button, Card, Empty, ErrorBox, PageTitle, Spinner, Stat, StateBadge } from "@/components/ui";
import { api, fmtMs, fmtPct, Json } from "@/lib/api";
import { useAsync } from "@/lib/hooks";

export default function Analytics() {
  const a = useAsync(() => api.get<Json>("/analytics/summary"), [], 8000);
  const f = useAsync(() => api.get<Json>("/failures"), [], 8000);
  const imp = useAsync(() => api.get<{ items: Json[] }>("/improvements"), []);
  const d = a.data;
  if (a.error) return <ErrorBox error={a.error} />;
  if (!d) return <Spinner />;
  const states = Object.entries(d.by_state as Record<string, number>);
  const max = Math.max(1, ...states.map(([, n]) => n));
  return (
    <>
      <PageTitle title="Analytics" sub="Only real recorded runs are counted. Success means independently verified, not agent-claimed." />
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Tasks" value={d.tasks_total} />
        <Stat label="Verified success rate" value={fmtPct(d.verified_success_rate)} />
        <Stat label="Avg duration" value={fmtMs(d.avg_duration_ms)} />
        <Stat
          label="Provider-reported cost"
          value={d.provider_reported_cost_usd == null ? "n/a" : `$${d.provider_reported_cost_usd}`}
          sub={d.cost_note ?? undefined}
        />
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Tasks by state">
          {states.length === 0 && <Empty>No tasks yet.</Empty>}
          <ul className="space-y-1 text-sm">
            {states.map(([k, n]) => (
              <li key={k} className="flex items-center gap-2">
                <span className="w-44 shrink-0 text-xs">{k.replaceAll("_", " ").toLowerCase()}</span>
                <div className="h-3 rounded bg-indigo-500" style={{ width: `${(n / max) * 100}%` }} role="img" aria-label={`${n}`} />
                <span className="text-xs">{n}</span>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Failures by class">
          {Object.keys(d.failures_by_class).length === 0 ? (
            <Empty>No failures recorded.</Empty>
          ) : (
            <ul className="space-y-1 text-sm">
              {Object.entries(d.failures_by_class as Record<string, number>).map(([k, n]) => (
                <li key={k} className="flex justify-between">
                  <span>{k}</span>
                  <b>{n}</b>
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="Skill reliability" className="md:col-span-2">
          {d.skills.length === 0 ? (
            <Empty>No skills.</Empty>
          ) : (
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-zinc-500">
                <tr>
                  <th>Skill</th>
                  <th>Runs</th>
                  <th>Verified</th>
                  <th>Rate</th>
                  <th>Avg</th>
                </tr>
              </thead>
              <tbody>
                {(d.skills as Json[]).map((s) => (
                  <tr key={s.slug} className="border-t border-zinc-100 dark:border-zinc-800">
                    <td className="py-1">{s.name}</td>
                    <td>{s.runs}</td>
                    <td>{s.verified}</td>
                    <td>{fmtPct(s.verified_rate)}</td>
                    <td>{fmtMs(s.avg_duration_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
        <Card
          title="Improvement proposals"
          className="md:col-span-2"
          actions={
            <Button
              variant="ghost"
              onClick={async () => {
                await api.post("/improvements/generate");
                await imp.reload();
              }}
            >
              Generate from failures
            </Button>
          }
        >
          {(imp.data?.items.length ?? 0) === 0 ? (
            <Empty>No proposals. Recurring failures (2+ of the same kind on a skill step) produce one.</Empty>
          ) : (
            <ul className="space-y-3 text-sm">
              {(imp.data?.items as Json[]).map((p) => (
                <li key={p.id} className="rounded border border-zinc-200 p-2 dark:border-zinc-800">
                  <div className="flex items-center gap-2">
                    <b>{p.summary}</b>
                    <StateBadge state={p.status} />
                  </div>
                  <p className="text-xs text-zinc-600">{p.suggestion}</p>
                  {p.draft_version_id && (
                    <p className="text-xs">
                      A <b>draft revision</b> was created. It changes nothing until you validate and approve it on the Skills page.
                    </p>
                  )}
                  {p.status === "PENDING" && (
                    <div className="mt-1 flex gap-2">
                      <Button
                        variant="ghost"
                        onClick={async () => {
                          await api.post(`/approvals/${p.id}/decision`, { approve: true });
                          await imp.reload();
                        }}
                      >
                        Acknowledge
                      </Button>
                      <Button
                        variant="ghost"
                        onClick={async () => {
                          await api.post(`/approvals/${p.id}/decision`, { approve: false });
                          await imp.reload();
                        }}
                      >
                        Dismiss
                      </Button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="Failure clusters" className="md:col-span-2">
          {(f.data?.clusters?.length ?? 0) === 0 ? (
            <Empty>No repeated failure patterns.</Empty>
          ) : (
            <ul className="space-y-2 text-sm">
              {(f.data?.clusters as Json[]).map((c, i) => (
                <li key={i}>
                  <b>{c.classification}</b> × {c.count} on <code>{c.skill}</code>{" "}
                  {c.failed_step && (
                    <>
                      at <code>{c.failed_step}</code>
                    </>
                  )}
                  <div className="text-xs text-zinc-500">{c.suggestion}</div>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}
