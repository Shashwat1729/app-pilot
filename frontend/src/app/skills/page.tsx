"use client";
import { useState } from "react";
import { Badge, Button, Card, Code, Empty, ErrorBox, PageTitle, RiskBadge, Spinner, StateBadge, inputCls } from "@/components/ui";
import { api, ApiError, fmtDate, fmtMs, fmtPct, Json, SkillSummary, Version } from "@/lib/api";
import { useAsync, useQueryParam } from "@/lib/hooks";

export default function Skills() {
  const [slug, setSlug] = useQueryParam("skill");
  return slug ? <Detail slug={slug} back={() => setSlug(null)} /> : <List open={setSlug} />;
}

function List({ open }: { open: (s: string) => void }) {
  const [q, setQ] = useState("");
  const list = useAsync(() => api.get<{ items: SkillSummary[] }>(`/skills?limit=100${q ? `&q=${encodeURIComponent(q)}` : ""}`), [q]);
  return (
    <>
      <PageTitle title="Skills" sub="Versioned, tested procedures. Only ACTIVE skills can be executed." />
      <input className={`${inputCls} mb-3 max-w-sm`} placeholder="Search skills" aria-label="Search skills" value={q} onChange={(e) => setQ(e.target.value)} />
      <ErrorBox error={list.error} />
      {list.loading && <Spinner />}
      {list.data?.items.length === 0 && <Empty>No skills yet. Teach one on the Learn page (or use “Load demo skill” on Home).</Empty>}
      <div className="grid gap-3 md:grid-cols-2">
        {list.data?.items.map((s) => (
          <button key={s.slug} className="text-left" onClick={() => open(s.slug)}>
            <Card
              title={
                <span className="flex items-center gap-2">
                  {s.name} {s.current && <StateBadge state={s.current.status} />}
                  {!s.enabled && <Badge>disabled</Badge>}
                </span>
              }
            >
              <p className="mb-2 line-clamp-2 text-sm text-zinc-600 dark:text-zinc-400">{s.description || "—"}</p>
              <div className="flex flex-wrap gap-3 text-xs text-zinc-500">
                <span>v{s.current?.version}</span>
                <span>{s.steps} steps</span>
                <span>{s.applications.join(", ")}</span>
                <span>
                  verified {fmtPct(s.current?.verified_rate)} of {s.current?.runs ?? 0} runs
                </span>
              </div>
            </Card>
          </button>
        ))}
      </div>
    </>
  );
}

function Detail({ slug, back }: { slug: string; back: () => void }) {
  const sk = useAsync(() => api.get<SkillSummary>(`/skills/${slug}`), [slug]);
  const [vid, setVid] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const s = sk.data;
  const sel = vid ?? s?.active_version_id ?? s?.versions?.[0]?.id ?? null;
  const ver = useAsync(() => (sel ? api.get<Version>(`/skills/versions/${sel}`) : Promise.resolve(null)), [sel]);
  const act = async (f: () => Promise<unknown>, ok: string) => {
    setErr(null);
    setMsg(null);
    try {
      await f();
      setMsg(ok);
      await sk.reload();
      await ver.reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  if (sk.error) return <ErrorBox error={sk.error} />;
  if (!s) return <Spinner />;
  const v = ver.data;
  const spec = v?.spec as Json | undefined;
  return (
    <>
      <button className="mb-3 text-sm text-indigo-600" onClick={back}>
        ← All skills
      </button>
      <PageTitle
        title={s.name}
        sub={s.description}
        actions={
          <>
            <Button
              variant="ghost"
              onClick={async () => {
                const b = await api.get<Blob>(`/skills/${slug}/export`);
                const a = document.createElement("a");
                a.href = URL.createObjectURL(b);
                a.download = `${slug}.skill`;
                a.click();
              }}
            >
              Export .skill
            </Button>
            <Button
              variant="ghost"
              onClick={async () => {
                const b = await api.get<Blob>(`/skills/${slug}/export?sign=true`);
                const a = document.createElement("a");
                a.href = URL.createObjectURL(b);
                a.download = `${slug}.signed.skill`;
                a.click();
              }}
            >
              Export signed
            </Button>
            <Button
              variant="danger"
              onClick={async () => {
                if (!window.confirm(`Delete "${s.name}" and all its versions? This cannot be undone.`)) return;
                try {
                  await api.del(`/skills/${slug}`);
                  back();
                } catch (e) {
                  setErr(e instanceof ApiError ? e.message : String(e));
                }
              }}
            >
              Delete
            </Button>
            {s.enabled ? (
              <Button
                variant="ghost"
                confirm="Disable this skill? It will stop matching requests until re-enabled."
                onClick={() => act(() => api.post(`/skills/${slug}/disable`), "Disabled")}
              >
                Disable
              </Button>
            ) : (
              <Button onClick={() => act(() => api.post(`/skills/${slug}/enable`), "Enabled")}>Enable</Button>
            )}
          </>
        }
      />
      <ErrorBox error={err} />
      {msg && (
        <p className="mb-2 text-sm text-emerald-700" role="status">
          {msg}
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-3">
        <Card title="Versions" className="md:col-span-1">
          <ul className="space-y-1 text-sm">
            {s.versions?.map((x) => (
              <li key={x.id}>
                <button
                  className={`flex w-full items-center justify-between rounded px-2 py-1 ${x.id === sel ? "bg-indigo-50 dark:bg-indigo-950" : ""}`}
                  onClick={() => setVid(x.id)}
                >
                  <span>
                    v{x.version}
                    {x.id === s.active_version_id && " ★"}
                  </span>
                  <StateBadge state={x.status} />
                </button>
              </li>
            ))}
          </ul>
          <Button
            variant="ghost"
            confirm="Roll back to the previous version? The current active version is deactivated."
            onClick={() => act(() => api.post(`/skills/${slug}/rollback`, {}), "Rolled back to the previous version")}
          >
            Roll back
          </Button>
        </Card>
        <div className="space-y-4 md:col-span-2">
          {v && spec && v.id !== sel && <Spinner />}
          {v && spec && v.id === sel && (
            <>
              <Card title={`Version ${v.version}`} actions={<VersionActions v={v} act={act} />}>
                <p className="text-sm">{v.change_description}</p>
                <div className="mt-2 flex flex-wrap gap-3 text-xs text-zinc-500">
                  <span>by {v.created_by}</span>
                  <span>{fmtDate(v.created_at)}</span>
                  <span>avg {fmtMs(v.avg_duration_ms)}</span>
                  <span>
                    {v.verified_successes}/{v.runs} verified
                  </span>
                  {v.imported_from && <Badge tone="amber">imported — untrusted until reviewed</Badge>}
                </div>
              </Card>
              <Card title="Inputs and outputs">
                <div className="grid gap-3 text-sm md:grid-cols-2">
                  <ul>
                    {(spec.inputs as Json[]).map((i) => (
                      <li key={i.name}>
                        <code>{i.name}</code>{" "}
                        <span className="text-zinc-500">
                          {i.type}
                          {i.required ? "" : " (optional)"}
                          {i.sensitive ? " · sensitive" : ""}
                        </span>
                      </li>
                    ))}
                  </ul>
                  <ul>
                    {(spec.expected_outputs as Json[]).map((o) => (
                      <li key={o.name}>
                        <code>{o.name}</code> <span className="text-zinc-500">{o.type}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              </Card>
              <Card title={`Steps (${spec.execution.steps.length})`}>
                <ol className="space-y-2 text-sm">
                  {(spec.execution.steps as Json[]).map((st, n) => (
                    <li key={st.id} className="rounded border border-zinc-200 p-2 dark:border-zinc-800">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-zinc-500">{n + 1}.</span>
                        <b>{st.action}</b>
                        <span>{st.target ? (st.target.name ?? st.target.label ?? st.target.text ?? st.target.test_id ?? st.target.css) : st.value}</span>
                        <RiskBadge risk={st.risk} />
                        {st.irreversible && <Badge tone="red">irreversible</Badge>}
                      </div>
                      <div className="mt-1 text-xs text-zinc-500">
                        evidence: {(st.evidence as string[]).join(", ") || "none"}
                        {st.note && ` · ${st.note}`}
                      </div>
                    </li>
                  ))}
                </ol>
              </Card>
              <Card title="Verification rules">
                <ul className="space-y-1 text-sm">
                  {(spec.verification.checks as Json[]).map((c) => (
                    <li key={c.id}>
                      <code>{c.kind}</code> {c.description}
                      {!c.mandatory && <Badge>optional</Badge>}
                    </li>
                  ))}
                </ul>
              </Card>
              {v.status === "DRAFT" && <DefinitionEditor key={`${v.id}-${v.created_at}-${JSON.stringify(v.spec).length}`} v={v} act={act} />}
              <DiffCard key={`diff-${v.id}`} slug={slug} versions={s.versions ?? []} current={v.id} />
              <ValidationCard key={`validation-${v.id}`} v={v} act={act} />
            </>
          )}
        </div>
      </div>
    </>
  );
}

function VersionActions({ v, act }: { v: Version; act: (f: () => Promise<unknown>, ok: string) => Promise<void> }) {
  const p = `/skills/versions/${v.id}`;
  return (
    <>
      {v.status === "TESTED" && (
        <Button onClick={() => act(() => api.post(`${p}/approve`, { activate: true }), "Approved and activated")}>Approve & activate</Button>
      )}
      {v.status === "APPROVED" && <Button onClick={() => act(() => api.post(`${p}/activate`), "Activated")}>Activate</Button>}
      {["DRAFT", "TESTED"].includes(v.status) && (
        <Button variant="danger" confirm="Reject this version?" onClick={() => act(() => api.post(`${p}/reject`, { note: "rejected in UI" }), "Rejected")}>
          Reject
        </Button>
      )}
      {["ACTIVE", "APPROVED", "TESTED", "DEPRECATED"].includes(v.status) && (
        <Button
          variant="ghost"
          onClick={() => act(() => api.post(`${p}/revision`, { spec: v.spec, change: "new revision", bump: "patch" }), "Draft revision created")}
        >
          New revision
        </Button>
      )}
    </>
  );
}

function ValidationCard({ v, act }: { v: Version; act: (f: () => Promise<unknown>, ok: string) => Promise<void> }) {
  // The server stores the report under `validation.tests` next to the overall `passed` and `at`.
  const raw = v.validation as Json | undefined;
  const val: Json | undefined = raw?.tests ? { ...raw.tests, passed: raw.passed, at: raw.at } : raw;
  const spec = v.spec as Json;
  const inputs = (spec.inputs as Json[]).filter((i) => !i.sensitive);
  const risky = (spec.execution.steps as Json[]).filter((s) => s.irreversible || s.risk === "HIGH");
  const [scen, setScen] = useState<Record<string, string>[]>([]);
  const [granted, setGranted] = useState<string[]>([]);
  const [replayOnly, setReplayOnly] = useState(false);
  const canValidate = ["DRAFT", "TESTED", "VALIDATING"].includes(v.status);
  const run = () =>
    act(
      () =>
        api.post(`/skills/versions/${v.id}/validate`, {
          extra_inputs: scen.filter((s) => Object.values(s).some(Boolean)),
          approved_steps: granted,
          allow_replay_only: replayOnly,
        }),
      "Validation finished — see results below",
    );
  return (
    <Card
      title={
        <span className="flex items-center gap-2">
          Validation {val?.results && (val.passed ? <Badge tone="green">passed</Badge> : <Badge tone="red">not passed</Badge>)}
        </span>
      }
    >
      {canValidate && (
        <div className="mb-4 space-y-3 rounded-md border border-zinc-200 p-3 text-sm dark:border-zinc-800">
          <p className="text-zinc-600">
            Demo applications generate unseen records automatically. For any other application, supply test inputs (use <b>safe</b> records you are happy to
            modify) and explicitly approve risky steps.
          </p>
          {scen.map((sc, n) => (
            <fieldset key={n} className="rounded border border-zinc-200 p-2 dark:border-zinc-700">
              <legend className="px-1 text-xs text-zinc-500">
                Test scenario {n + 1}{" "}
                <button className="ml-2 text-red-600" aria-label={`Remove scenario ${n + 1}`} onClick={() => setScen(scen.filter((_, j) => j !== n))}>
                  remove
                </button>
              </legend>
              <div className="grid gap-2 md:grid-cols-2">
                {inputs.map((i) => (
                  <label key={i.name} className="text-xs">
                    {i.name}
                    <input
                      className={inputCls}
                      value={sc[i.name] ?? ""}
                      onChange={(e) => setScen(scen.map((x, j) => (j === n ? { ...x, [i.name]: e.target.value } : x)))}
                    />
                  </label>
                ))}
              </div>
            </fieldset>
          ))}
          <Button variant="ghost" onClick={() => setScen([...scen, {}])}>
            + Add test scenario
          </Button>
          {risky.length > 0 && (
            <div>
              <p className="mb-1 font-medium">Approve risky steps for this validation run</p>
              {risky.map((s) => (
                <label key={s.id} className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={granted.includes(s.id)}
                    onChange={(e) => setGranted(e.target.checked ? [...granted, s.id] : granted.filter((x) => x !== s.id))}
                  />
                  <RiskBadge risk={s.risk} />
                  {s.irreversible && <Badge tone="red">irreversible</Badge>}
                  <span>
                    {s.action} {s.target?.name ?? s.target?.label ?? s.note ?? ""}
                  </span>
                </label>
              ))}
            </div>
          )}
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={replayOnly} onChange={(e) => setReplayOnly(e.target.checked)} />
            Accept replay-only evidence (WEAK: only the demonstration itself was re-run)
          </label>
          <Button onClick={run}>Run validation</Button>
        </div>
      )}
      {!val?.results ? (
        <p className="text-sm text-zinc-500">Not validated yet. A skill can only be approved after it passes independently verified scenarios.</p>
      ) : (
        <>
          <p className="mb-2 text-xs text-zinc-500">
            {val.unseen_tested} unseen-input scenario(s) passed · {fmtDate(val.at)}
          </p>
          {(val.warnings as string[]).map((w) => (
            <p key={w} className="mb-1 text-sm text-amber-700">
              ⚠ {w}
            </p>
          ))}
          <ul className="space-y-1 text-sm">
            {(val.results as Json[]).map((r) => (
              <li key={r.id}>
                <StateBadge state={r.passed ? "PASSED" : "FAILED"} /> <b>{r.id}</b>{" "}
                <span className="text-zinc-500">
                  ({r.origin}) {r.detail}
                </span>
              </li>
            ))}
          </ul>
          <details className="mt-2">
            <summary className="cursor-pointer text-xs text-zinc-500">Raw report</summary>
            <Code value={val} />
          </details>
        </>
      )}
    </Card>
  );
}

function DefinitionEditor({ v, act }: { v: Version; act: (f: () => Promise<unknown>, ok: string) => Promise<void> }) {
  const [text, setText] = useState(() => JSON.stringify(v.spec, null, 2));
  const [open, setOpen] = useState(false);
  const [bad, setBad] = useState<string | null>(null);
  const save = async () => {
    let spec: unknown;
    try {
      spec = JSON.parse(text);
    } catch (e) {
      setBad(`Not valid JSON: ${String(e)}`);
      return;
    }
    setBad(null);
    await act(() => api.put(`/skills/versions/${v.id}`, { spec, change: "edited in UI" }), "Draft saved (re-validate before approving)");
  };
  return (
    <Card
      title="Definition (draft only)"
      actions={
        <Button variant="ghost" onClick={() => setOpen(!open)}>
          {open ? "Hide" : "Edit"}
        </Button>
      }
    >
      {open ? (
        <>
          <label htmlFor="spec-editor" className="mb-1 block text-xs text-zinc-500">
            Skill spec as JSON. The server re-validates the schema, risk floor and grounding; saving clears earlier validation results.
          </label>
          <textarea
            id="spec-editor"
            className={`${inputCls} h-80 font-mono text-xs`}
            value={text}
            onChange={(e) => setText(e.target.value)}
            spellCheck={false}
          />
          {bad && (
            <p className="mt-1 text-sm text-red-600" role="alert">
              {bad}
            </p>
          )}
          <div className="mt-2">
            <Button onClick={save}>Save draft</Button>
          </div>
        </>
      ) : (
        <p className="text-sm text-zinc-500">Open the editor to change steps, inputs or verification of this draft.</p>
      )}
    </Card>
  );
}

function DiffCard({ slug, versions, current }: { slug: string; versions: Version[]; current: string }) {
  const [other, setOther] = useState("");
  const [diff, setDiff] = useState<Json | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const cur = versions.find((x) => x.id === current);
  const others = versions.filter((x) => x.id !== current);
  if (others.length === 0 || !cur) return null;
  const run = async (id: string) => {
    setOther(id);
    setDiff(null);
    setErr(null);
    if (!id) return;
    try {
      setDiff(await api.get<Json>(`/skills/${slug}/diff?from_version=${encodeURIComponent(id)}&to_version=${encodeURIComponent(cur.version)}`));
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <Card title="Compare with another version">
      <label htmlFor="diff-from" className="sr-only">
        Compare from version
      </label>
      <select id="diff-from" className={inputCls} value={other} onChange={(e) => run(e.target.value)}>
        <option value="">Choose a version to compare against…</option>
        {others.map((x) => (
          <option key={x.id} value={x.version}>
            v{x.version} ({x.status})
          </option>
        ))}
      </select>
      <ErrorBox error={err} />
      {diff && <pre className="mt-2 max-h-72 overflow-auto rounded bg-zinc-100 p-2 text-xs dark:bg-zinc-900">{JSON.stringify(diff, null, 2)}</pre>}
    </Card>
  );
}
