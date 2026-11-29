"use client";
import Link from "next/link";
import TaskPanel from "@/components/TaskPanel";
import { Empty, ErrorBox, PageTitle, Spinner, StateBadge, Card } from "@/components/ui";
import { api, fmtDate, Task } from "@/lib/api";
import { useAsync, useQueryParam } from "@/lib/hooks";

export default function Executions() {
  const [taskId, setTaskId] = useQueryParam("task");
  const list = useAsync(() => api.get<{ total: number; items: Task[] }>("/tasks?limit=50"), [], 4000);
  if (taskId)
    return (
      <>
        <button className="mb-3 text-sm text-indigo-600" onClick={() => setTaskId(null)}>
          ← All executions
        </button>
        <TaskPanel key={taskId} taskId={taskId} />
      </>
    );
  return (
    <>
      <PageTitle title="Executions" sub="Every task, its state and its verification result." />
      <ErrorBox error={list.error} />
      {list.loading && <Spinner />}
      {list.data && list.data.items.length === 0 && (
        <Empty>
          No executions yet. Run something from the{" "}
          <Link className="text-indigo-600" href="/assistant">
            Assistant
          </Link>
          .
        </Empty>
      )}
      {list.data && list.data.items.length > 0 && (
        <Card>
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-zinc-500">
              <tr>
                <th className="py-1">Request</th>
                <th>State</th>
                <th>Verified</th>
                <th>When</th>
              </tr>
            </thead>
            <tbody>
              {list.data.items.map((t) => (
                <tr
                  key={t.id}
                  className="cursor-pointer border-t border-zinc-100 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-800"
                  tabIndex={0}
                  aria-label={`Open task: ${t.request}`}
                  onClick={() => setTaskId(t.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setTaskId(t.id);
                    }
                  }}
                >
                  <td className="max-w-md truncate py-2 pr-2">{t.request}</td>
                  <td>
                    <StateBadge state={t.state} />
                  </td>
                  <td>{t.report?.verified ? "yes" : t.state === "COMPLETED" ? "human-confirmed" : "—"}</td>
                  <td className="text-xs text-zinc-500">{fmtDate(t.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </>
  );
}
