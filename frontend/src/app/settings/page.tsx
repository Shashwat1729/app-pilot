"use client";
import { useState, useSyncExternalStore } from "react";
import { Badge, Button, Card, Code, ErrorBox, PageTitle, Spinner, inputCls } from "@/components/ui";
import { api, ApiError, fmtDate, hasToken, Json, setToken } from "@/lib/api";
import { useAsync } from "@/lib/hooks";

export default function Settings() {
  const set = useAsync(() => api.get<Json>("/settings"), []);
  const prov = useAsync(() => api.get<{ items: Json[] }>("/providers"), []);
  const mem = useAsync(() => api.get<{ items: Json[] }>("/memory"), []);
  const aud = useAsync(() => api.get<Json>("/audit?limit=15"), []);
  const [err, setErr] = useState<string | null>(null);
  // The token lives in browser storage, which the prerender cannot see: read it as external state so hydration matches.
  const stored = useSyncExternalStore(
    () => () => {},
    hasToken,
    () => false,
  );
  const [newTok, setNewTok] = useState<Json | null>(null);
  const [tokName, setTokName] = useState("");
  const [tokRole, setTokRole] = useState("member");
  const [memText, setMemText] = useState("");
  const [memLayer, setMemLayer] = useState("user");
  const guard = async (f: () => Promise<unknown>, after?: () => Promise<unknown>) => {
    setErr(null);
    try {
      await f();
      await after?.();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <>
      <PageTitle title="Settings" />
      <ErrorBox error={err} />
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Runtime">
          {!set.data ? (
            <Spinner />
          ) : (
            <dl className="space-y-1 text-sm">
              {Object.entries(set.data).map(([k, v]) => (
                <div key={k} className="flex justify-between">
                  <dt className="text-zinc-500">{k}</dt>
                  <dd>{String(v)}</dd>
                </div>
              ))}
            </dl>
          )}
        </Card>
        <Card title="Providers">
          <ul className="space-y-2 text-sm">
            {prov.data?.items.map((p) => (
              <li key={p.name}>
                <div className="flex items-center gap-2">
                  <b>{p.name}</b>
                  <Badge tone={p.status === "available" ? "green" : "amber"}>{p.status.replace("_", " ")}</Badge>
                  <span className="text-xs text-zinc-500">{p.kind}</span>
                </div>
                <div className="text-xs text-zinc-500">{p.note}</div>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="API access">
          <p className="mb-2 text-sm text-zinc-600">Stored token: {stored ? "set" : "none"} (browser local storage).</p>
          {stored && (
            <Button
              variant="ghost"
              onClick={() => {
                setToken(null);
                location.reload();
              }}
            >
              Forget token
            </Button>
          )}
          <div className="mt-3 grid grid-cols-3 gap-2">
            <input
              className={`${inputCls} col-span-2`}
              placeholder="New user name"
              aria-label="New user name"
              value={tokName}
              onChange={(e) => setTokName(e.target.value)}
            />
            <select className={inputCls} value={tokRole} onChange={(e) => setTokRole(e.target.value)} aria-label="Role">
              <option>member</option>
              <option>admin</option>
            </select>
          </div>
          <div className="mt-2">
            <Button disabled={!tokName} onClick={() => guard(async () => setNewTok(await api.post<Json>("/tokens", { name: tokName, role: tokRole })))}>
              Create user token
            </Button>
          </div>
          {newTok && (
            <div className="mt-2 rounded bg-amber-50 p-2 text-xs dark:bg-amber-950">
              <b>Copy now — shown once:</b>
              <code className="mt-1 block break-all">{newTok.token}</code>
            </div>
          )}
        </Card>
        <Card title="Memory (preferences the assistant may use)">
          <div className="mb-2 flex gap-2">
            <select className={inputCls} value={memLayer} onChange={(e) => setMemLayer(e.target.value)} aria-label="Layer">
              {["user", "application", "skill", "history"].map((l) => (
                <option key={l}>{l}</option>
              ))}
            </select>
            <input
              className={inputCls}
              value={memText}
              onChange={(e) => setMemText(e.target.value)}
              placeholder="e.g. I prefer category names in Title Case"
              aria-label="Memory text"
            />
            <Button
              disabled={!memText}
              onClick={() =>
                guard(
                  () => api.post("/memory", { layer: memLayer, content: memText }),
                  async () => {
                    setMemText("");
                    await mem.reload();
                  },
                )
              }
            >
              Add
            </Button>
          </div>
          <ul className="space-y-1 text-sm">
            {mem.data?.items.map((m) => (
              <li key={m.id} className="flex justify-between gap-2">
                <span>
                  <Badge>{m.layer}</Badge> {m.content}
                </span>
                <button
                  className="text-red-600"
                  aria-label="Delete memory"
                  onClick={() => window.confirm("Delete this memory note?") && guard(() => api.del(`/memory/${m.id}`), mem.reload)}
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <Card
          title={
            <span className="flex items-center gap-2">
              Audit log {aud.data && <Badge tone={aud.data.chain_valid ? "green" : "red"}>{aud.data.chain_valid ? "hash chain intact" : "CHAIN BROKEN"}</Badge>}
            </span>
          }
          className="md:col-span-2"
        >
          {aud.error ? (
            <p className="text-sm text-zinc-500">{aud.error.status === 403 ? "Admins only." : aud.error.message}</p>
          ) : (
            <ul className="space-y-1 text-xs">
              {(aud.data?.items as Json[] | undefined)?.map((e) => (
                <li key={e.id} className="flex gap-2">
                  <span className="w-40 shrink-0 text-zinc-500">{fmtDate(e.ts)}</span>
                  <b>{e.action}</b>
                  <span className="truncate text-zinc-500">{e.subject}</span>
                </li>
              ))}
            </ul>
          )}
          <details className="mt-2">
            <summary className="cursor-pointer text-xs text-zinc-500">Raw</summary>
            <Code value={aud.data ?? {}} />
          </details>
        </Card>
      </div>
    </>
  );
}
