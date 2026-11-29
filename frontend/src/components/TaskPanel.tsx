"use client";
import { useState } from "react";
import { api, ApiError, fmtDate, fmtMs, Json, Task, TERMINAL, Approval } from "@/lib/api";
import { useAsync } from "@/lib/hooks";
import { Badge, Button, Card, Code, ErrorBox, Field, inputCls, RiskBadge, StateBadge } from "./ui";

/** Full live view of one task: state, human-in-the-loop controls, steps, the four-way verification record, and the event log. */
export default function TaskPanel({ taskId }: { taskId: string }) {
  const [settled, setSettled] = useState(false); // stop polling once the task reached a terminal state
  const task = useAsync(
    async () => {
      const r = await api.get<Task & Json>(`/tasks/${taskId}`);
      if (TERMINAL.includes(r.state)) setSettled(true);
      return r;
    },
    [taskId],
    settled ? undefined : 1200,
  );
  const events = useAsync(() => api.get<{ items: Json[] }>(`/tasks/${taskId}/events`), [taskId, settled], settled ? undefined : 2000);
  const approvals = useAsync(() => api.get<{ items: Approval[] }>(`/approvals?status=PENDING`), [taskId, settled], settled ? undefined : 2000);
  const [err, setErr] = useState<string | null>(null);
  const t = task.data;
  if (!t && task.error) return <ErrorBox error={task.error} />;
  if (!t) return <p className="text-sm text-zinc-500">Loading task…</p>;
  const run = async (f: () => Promise<unknown>) => {
    setErr(null);
    try {
      await f();
      await task.reload();
      await approvals.reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  const myApproval = approvals.data?.items.find((a) => a.subject_id === t.id);
  const verification = t.verification as Json | undefined;
  const steps = ((t.executions as Json[] | undefined) ?? []).at(-1)?.steps as Json[] | undefined;
  const sel = t.plan?.selected as Json | undefined;
  return (
    <div className="space-y-4">
      <Card
        title={
          <span className="flex items-center gap-2">
            Task <code className="text-xs">{t.id}</code> <StateBadge state={t.state} />
          </span>
        }
        actions={
          !TERMINAL.includes(t.state) && (
            <Button variant="ghost" confirm="Cancel this task?" onClick={() => run(() => api.post(`/tasks/${t.id}/cancel`))}>
              Cancel
            </Button>
          )
        }
      >
        <p className="mb-2 text-sm">{t.request}</p>
        {t.error && <ErrorBox error={`${t.error_class ?? "error"}: ${t.error}`} />}
        {t.state === "COMPLETED" && t.report?.verified && <p className="text-sm text-emerald-700">Independently verified.</p>}
        {t.state === "COMPLETED" && !t.report?.verified && (
          <p className="text-sm text-amber-700">
            Completed after human confirmation — <b>not</b> independently verified.
          </p>
        )}
        <ErrorBox error={err} />
      </Card>

      {t.state === "WAITING_FOR_INPUT" && <InputForm task={t} onSubmit={(values) => run(() => api.post(`/tasks/${t.id}/input`, { values }))} />}

      {t.state === "WAITING_FOR_APPROVAL" && (
        <Card title="Approval required">
          {myApproval ? (
            <>
              <p className="mb-2 text-sm">{myApproval.summary}</p>
              <ul className="mb-3 space-y-1 text-sm">
                {(myApproval.details?.items as Json[] | undefined)?.map((i) => (
                  <li key={i.step_id} className="flex items-center gap-2">
                    <RiskBadge risk={i.risk} />
                    {i.irreversible && <Badge tone="red">irreversible</Badge>}
                    <span>{i.description}</span>
                  </li>
                ))}
              </ul>
              <div className="flex gap-2">
                <Button
                  confirm="Approve this run, including its high-risk steps?"
                  onClick={() => run(() => api.post(`/approvals/${myApproval.id}/decision`, { approve: true }))}
                >
                  Approve this run
                </Button>
                <Button
                  variant="danger"
                  confirm="Reject this run?"
                  onClick={() => run(() => api.post(`/approvals/${myApproval.id}/decision`, { approve: false }))}
                >
                  Reject
                </Button>
              </div>
            </>
          ) : (
            <p className="text-sm text-zinc-500">Loading approval…</p>
          )}
        </Card>
      )}

      {t.state === "NEEDS_INTERVENTION" && <Intervention task={t} run={run} />}

      {t.plan?.router && <RouterCard router={t.plan.router as Json} />}

      {sel && (
        <Card title="Plan">
          <p className="text-sm">
            Skill <b>{sel.skill}</b> v{sel.version} · max risk <RiskBadge risk={t.plan?.policy?.risk ?? "LOW"} />
          </p>
          <p className="mt-1 text-xs text-zinc-500">
            Match score {Number(sel.score).toFixed(2)} — {sel.explanation}
          </p>
          {((t.plan?.memory as Json[] | undefined)?.length ?? 0) > 0 && (
            <div className="mt-2 text-xs">
              <span className="font-medium">Remembered notes (advisory — never change what runs):</span>
              <ul className="list-disc pl-5 text-zinc-600">
                {((t.plan?.memory ?? []) as Json[]).map((r) => (
                  <li key={r.id}>
                    <Badge>{r.layer}</Badge> {r.content}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <details className="mt-2">
            <summary className="cursor-pointer text-xs text-zinc-500">Resolved inputs and where each came from</summary>
            <Code value={{ inputs: t.inputs, sources: t.plan?.input_sources }} />
          </details>
        </Card>
      )}

      {steps && steps.length > 0 && (
        <Card title="Steps">
          <ol className="space-y-1 text-sm">
            {steps.map((st) => (
              <li key={st.step_id} className="flex flex-wrap items-center gap-2">
                <StateBadge state={String(st.status ?? "").toUpperCase()} />
                <span className="font-mono text-xs">{st.step_id}</span>
                <span className="text-zinc-500">{st.description ?? st.action}</span>
                {st.error && <span className="text-red-600">{st.error}</span>}
              </li>
            ))}
          </ol>
        </Card>
      )}

      {t.report?.verification_status && (
        <Card title="Verification — four separate facts">
          <dl className="grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
            <div>
              <dt className="text-xs text-zinc-500">Agent reported success</dt>
              <dd>{String(t.report.agent_reported_success)}</dd>
            </div>
            <div>
              <dt className="text-xs text-zinc-500">Provider reported</dt>
              <dd>
                {String(t.report.provider_status)}
                {t.report.is_mock ? " (mock)" : ""}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-zinc-500">Independently observed</dt>
              <dd>{Object.keys(t.report.observed ?? {}).length > 0 || verification?.checks?.length ? "yes" : "no"}</dd>
            </div>
            <div>
              <dt className="text-xs text-zinc-500">Verified</dt>
              <dd>
                <StateBadge state={String(t.report.verification_status)} />
              </dd>
            </div>
          </dl>
          {t.report.human_reason && <p className="mt-2 text-sm">{t.report.human_reason}</p>}
          {(t.report.failed_checks?.length ?? 0) > 0 && <p className="mt-1 text-sm text-red-700">Failed checks: {t.report.failed_checks.join(", ")}</p>}
          {verification?.checks && (
            <details className="mt-2">
              <summary className="cursor-pointer text-xs text-zinc-500">Check results</summary>
              <Code value={verification.checks} />
            </details>
          )}
        </Card>
      )}

      {Object.keys(t.outputs ?? {}).length > 0 && (
        <Card title="Outputs">
          <Code value={t.outputs} />
        </Card>
      )}

      <Card title="Event log">
        <ul className="space-y-1 text-xs">
          {(events.data?.items ?? []).map((e) => (
            <li key={e.seq} className="flex gap-2">
              <span className="w-40 shrink-0 text-zinc-500">{fmtDate(e.ts)}</span>
              <b>{e.type}</b>
              <span className="truncate text-zinc-500">{e.data?.to ? `→ ${e.data.to}` : e.data?.step_id ? `${e.data.step_id}: ${e.data.status}` : ""}</span>
            </li>
          ))}
        </ul>
        <p className="mt-2 text-xs text-zinc-500">Duration {fmtMs(t.report?.duration_ms)}</p>
      </Card>
    </div>
  );
}

const NO_SKILL: Record<string, string> = {
  model_called_no_tool: "called no skill",
  model_called_several_tools: "called more than one skill",
  model_called_unknown_tool: "named a skill that does not exist",
};

/** What the optional Moss router decided. Shown only when routing is on; policy and verification still apply afterwards. */
function RouterCard({ router }: { router: Json }) {
  if (!router.used) {
    return (
      <Card title="Skill choice: local matching">
        <p className="text-sm text-amber-700">No usable answer from Moss, so local matching was used.</p>
        {router.error && <p className="mt-1 text-xs text-zinc-500">{String(router.error)}</p>}
      </Card>
    );
  }
  const names = (v: unknown) => ((v as string[] | undefined)?.length ? (v as string[]).join(", ") : "none");
  return (
    <Card title="Skill choice: Moss Inference">
      <p className="text-sm">
        {router.skill ? (
          <>
            <code>{router.model}</code> chose <b>{router.skill}</b>
          </>
        ) : (
          <>
            <code>{router.model}</code> {NO_SKILL[String(router.reason)] ?? "did not choose a skill"}, so nothing was run.
          </>
        )}{" "}
        <Badge>{router.latency_ms} ms</Badge>
      </p>
      {router.skill && (
        <p className="mt-1 text-xs text-zinc-500">
          Model values that passed the local check: {names(router.args)}. Dropped: {names(router.rejected_args)}.
        </p>
      )}
      <p className="mt-1 text-xs text-zinc-400">
        Request id {router.request_id ?? "not returned"} · reason: {router.reason}
      </p>
    </Card>
  );
}

function InputForm({ task, onSubmit }: { task: Task; onSubmit: (v: Json) => void }) {
  const [vals, setVals] = useState<Json>({});
  return (
    <Card title="More information needed">
      <p className="mb-2 text-sm text-zinc-600">Nothing has been executed. Please provide:</p>
      <div className="space-y-2">
        {task.missing_inputs.map((n) => (
          <Field key={n} label={n}>
            <input className={inputCls} value={vals[n] ?? ""} onChange={(e) => setVals({ ...vals, [n]: e.target.value })} />
          </Field>
        ))}
      </div>
      <div className="mt-3">
        <Button disabled={task.missing_inputs.some((n) => !vals[n])} onClick={() => onSubmit(vals)}>
          Continue
        </Button>
      </div>
    </Card>
  );
}

function Intervention({ task, run }: { task: Task; run: (f: () => Promise<unknown>) => Promise<void> }) {
  const [note, setNote] = useState("");
  const [ack, setAck] = useState(false);
  const post = (outcome: string) => run(() => api.post(`/tasks/${task.id}/intervention`, { outcome, note, acknowledge_irreversible: ack }));
  return (
    <Card title="Needs your decision">
      <p className="mb-2 text-sm">The run was interrupted and a step that may have changed data could have executed. Check the application, then choose:</p>
      <Field label="Note">
        <input className={inputCls} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      <label className="my-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} /> I understand a retry may repeat an irreversible action
      </label>
      <div className="flex gap-2">
        <Button
          confirm="Mark this task as done WITHOUT independent verification?"
          onClick={() => post("confirm")}
          title="Mark as done (recorded as NOT independently verified)"
        >
          It worked — confirm
        </Button>
        <Button variant="ghost" disabled={!ack} onClick={() => post("retry")}>
          Retry
        </Button>
        <Button variant="danger" confirm="Mark this task as failed?" onClick={() => post("fail")}>
          Mark failed
        </Button>
      </div>
    </Card>
  );
}
