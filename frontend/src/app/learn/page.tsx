"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, Code, Empty, ErrorBox, Field, PageTitle, StateBadge, inputCls } from "@/components/ui";
import { api, ApiError, AppRow, Json } from "@/lib/api";
import { useAsync } from "@/lib/hooks";

const ACTIONS = ["navigate", "click", "fill", "select", "extract_text", "press", "wait_for"];

export default function Learn() {
  const apps = useAsync(() => api.get<{ items: AppRow[] }>("/applications"), []);
  const demos = useAsync(() => api.get<{ items: Json[] }>("/demonstrations"), [], 4000);
  const [app, setApp] = useState("");
  const [intent, setIntent] = useState("");
  const [mode, setMode] = useState<"browser" | "guided">("browser");
  const [steps, setSteps] = useState<Json[]>([{ action: "navigate", target: null, value: "/" }]);
  const [err, setErr] = useState<string | null>(null);
  const [ex, setEx] = useState<Json>({ skill_id: "", name: "" });
  const [selected, setSelected] = useState<Json | null>(null);
  const [result, setResult] = useState<Json | null>(null);
  const guard = async (f: () => Promise<unknown>) => {
    setErr(null);
    try {
      await f();
      await demos.reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  const NEEDS_TARGET = ["click", "fill", "select", "extract_text"];
  const stepsOk = steps.length > 0 && steps.every((s) => (!NEEDS_TARGET.includes(s.action) || !!s.target) && (s.action !== "navigate" || !!s.value));
  const slug = app || apps.data?.items[0]?.slug || "";
  return (
    <>
      <PageTitle title="Learn" sub="Show AppPilot a task once. It records evidence, extracts a typed skill, and never invents steps." />
      <ErrorBox error={err ?? apps.error} />
      <Card title="1 · Demonstrate">
        <div className="mb-3 flex gap-2" role="tablist">
          {(["browser", "guided"] as const).map((m) => (
            <button
              key={m}
              role="tab"
              aria-selected={mode === m}
              className={`rounded-md px-3 py-1 text-sm ${mode === m ? "bg-indigo-600 text-white" : "border"}`}
              onClick={() => setMode(m)}
            >
              {m === "browser" ? "Browser recording" : "Guided (scripted)"}
            </button>
          ))}
        </div>
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Application">
            <select className={inputCls} value={slug} onChange={(e) => setApp(e.target.value)}>
              {apps.data?.items.map((a) => (
                <option key={a.slug} value={a.slug}>
                  {a.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="What are you teaching?">
            <input className={inputCls} value={intent} onChange={(e) => setIntent(e.target.value)} placeholder="Process a customer enquiry" />
          </Field>
        </div>
        {mode === "browser" ? (
          <p className="mt-3 text-sm text-zinc-600">
            A visible browser window opens on the machine running the backend. Perform the task as normal (Alt+click a value to capture it as an output), then
            press <b>Stop</b> here.
          </p>
        ) : (
          <div className="mt-3 space-y-2">
            {steps.map((s, i) => (
              <div key={i} className="grid grid-cols-12 gap-2">
                <select
                  className={`${inputCls} col-span-3`}
                  value={s.action}
                  onChange={(e) => setSteps(steps.map((x, j) => (j === i ? { ...x, action: e.target.value } : x)))}
                  aria-label="Action"
                >
                  {ACTIONS.map((a) => (
                    <option key={a}>{a}</option>
                  ))}
                </select>
                <input
                  className={`${inputCls} col-span-4`}
                  placeholder="Target (label or accessible name)"
                  aria-label="Target"
                  value={s.target?.label ?? ""}
                  onChange={(e) => setSteps(steps.map((x, j) => (j === i ? { ...x, target: e.target.value ? { label: e.target.value } : null } : x)))}
                />
                <input
                  className={`${inputCls} col-span-4`}
                  placeholder="Value"
                  aria-label="Value"
                  value={s.value ?? ""}
                  onChange={(e) => setSteps(steps.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)))}
                />
                <button className="col-span-1 text-sm text-red-600" aria-label="Remove step" onClick={() => setSteps(steps.filter((_, j) => j !== i))}>
                  ✕
                </button>
              </div>
            ))}
            <Button variant="ghost" onClick={() => setSteps([...steps, { action: "click", target: null, value: "" }])}>
              + Add action
            </Button>
          </div>
        )}
        <div className="mt-3">
          <Button
            disabled={!slug || intent.length < 3 || (mode === "guided" && !stepsOk)}
            title={mode === "guided" && !stepsOk ? "Every click/fill/select/extract needs a target and navigate needs a path" : undefined}
            onClick={() =>
              guard(async () => {
                if (mode === "browser") await api.post("/demonstrations", { application: slug, intent });
                else
                  await api.post("/demonstrations/guided", {
                    application: slug,
                    intent,
                    actions: steps.map((s) => ({ action: s.action, target: s.target, value: s.value || null })),
                  });
              })
            }
          >
            {mode === "browser" ? "Start recording" : "Run & record"}
          </Button>
        </div>
      </Card>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <Card title="2 · Demonstrations">
          {demos.data?.items.length === 0 && <Empty>None yet.</Empty>}
          <ul className="space-y-2 text-sm">
            {demos.data?.items.map((d) => (
              <li key={d.id} className="flex items-center justify-between gap-2 rounded border border-zinc-200 p-2 dark:border-zinc-800">
                <div>
                  <div className="font-medium">{d.intent}</div>
                  <div className="text-xs text-zinc-500">
                    {d.application} · {d.mode} · {d.event_count} events
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <StateBadge state={d.status} />
                  {d.status === "RECORDING" && <Button onClick={() => guard(() => api.post(`/demonstrations/${d.id}/stop`))}>Stop</Button>}
                  {["STOPPED", "EXTRACTED"].includes(d.status) && (
                    <Button
                      variant="ghost"
                      onClick={() => {
                        setSelected(d);
                        setResult(null);
                        setEx({ skill_id: "", name: d.intent });
                      }}
                    >
                      Extract
                    </Button>
                  )}
                  {d.skill_version_id ? (
                    <Link className="text-indigo-600" href="/skills">
                      skill →
                    </Link>
                  ) : d.status === "RECORDING" ? null : (
                    <Button
                      variant="ghost"
                      confirm={`Discard the demonstration "${d.intent}" and its recorded trace?`}
                      onClick={() => guard(() => api.del(`/demonstrations/${d.id}`))}
                    >
                      Discard
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="3 · Extract a skill">
          {!selected ? (
            <Empty>Pick a stopped demonstration.</Empty>
          ) : (
            <div className="space-y-3">
              <Field label="Skill id" hint="lowercase-with-dashes">
                <input className={inputCls} value={ex.skill_id} onChange={(e) => setEx({ ...ex, skill_id: e.target.value })} />
              </Field>
              <Field label="Name">
                <input className={inputCls} value={ex.name} onChange={(e) => setEx({ ...ex, name: e.target.value })} />
              </Field>
              <Field label="Description">
                <input className={inputCls} value={ex.description ?? ""} onChange={(e) => setEx({ ...ex, description: e.target.value })} />
              </Field>
              <Button
                disabled={!ex.skill_id || !ex.name}
                onClick={() => guard(async () => setResult(await api.post<Json>(`/demonstrations/${selected.id}/extract`, ex)))}
              >
                Extract draft skill
              </Button>
              {result && (
                <div className="text-sm">
                  <Badge tone="green">draft created</Badge> v{result.version.version} — every step cites trace evidence.{" "}
                  <Link className="text-indigo-600" href="/skills">
                    Review &amp; validate →
                  </Link>
                  <details className="mt-2">
                    <summary className="cursor-pointer text-xs text-zinc-500">Extraction report</summary>
                    <Code value={result.demonstration.extraction_report} />
                  </details>
                </div>
              )}
            </div>
          )}
        </Card>
      </div>
    </>
  );
}
