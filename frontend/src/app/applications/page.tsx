"use client";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorBox, Field, PageTitle, Spinner, inputCls } from "@/components/ui";
import { api, ApiError, AppRow } from "@/lib/api";
import { useAsync } from "@/lib/hooks";

const PERMS = [
  ["browser_read", "Read pages"],
  ["browser_write", "Fill forms / change fields"],
  ["browser_submit", "Submit / irreversible actions"],
];

export default function Applications() {
  const list = useAsync(() => api.get<{ items: AppRow[] }>("/applications"), []);
  const [f, setF] = useState({ slug: "", name: "", base_url: "", perms: ["browser_read"] as string[] });
  const [err, setErr] = useState<string | null>(null);
  const guard = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try {
      await fn();
      await list.reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <>
      <PageTitle title="Applications" sub="Skills may only touch applications registered here, on the domains and with the permissions you grant." />
      <ErrorBox error={err ?? list.error} />
      {list.loading && <Spinner />}
      {list.data?.items.length === 0 && <Empty>No applications registered.</Empty>}
      <div className="mb-6 grid gap-3 md:grid-cols-2">
        {list.data?.items.map((a) => (
          <Card
            key={a.id}
            title={
              <span className="flex items-center gap-2">
                {a.name} {a.is_demo && <Badge tone="blue">demo</Badge>}
              </span>
            }
            actions={
              <Button
                variant="danger"
                confirm={`Remove application "${a.name}"? Skills that target it will no longer be able to run.`}
                onClick={() => guard(() => api.del(`/applications/${a.slug}`))}
              >
                Remove
              </Button>
            }
          >
            <p className="text-sm">
              <code>{a.base_url}</code>
            </p>
            <p className="mt-1 text-xs text-zinc-500">Allowed domains: {a.allowed_domains.join(", ")}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {PERMS.map(([k, label]) => (
                <label key={k} className="flex items-center gap-1 text-xs">
                  <input
                    type="checkbox"
                    checked={a.granted_permissions.includes(k)}
                    onChange={(e) =>
                      guard(() =>
                        api.patch(`/applications/${a.slug}`, {
                          granted_permissions: e.target.checked ? [...a.granted_permissions, k] : a.granted_permissions.filter((x) => x !== k),
                        }),
                      )
                    }
                  />
                  {label}
                </label>
              ))}
            </div>
          </Card>
        ))}
      </div>
      <Card title="Register an application">
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Slug" hint="lowercase, e.g. my-crm">
            <input className={inputCls} value={f.slug} onChange={(e) => setF({ ...f, slug: e.target.value })} />
          </Field>
          <Field label="Name">
            <input className={inputCls} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
          </Field>
          <Field label="Base URL" hint="http(s) only">
            <input className={inputCls} value={f.base_url} onChange={(e) => setF({ ...f, base_url: e.target.value })} placeholder="https://app.example.com" />
          </Field>
        </div>
        <div className="mt-3 flex flex-wrap gap-3">
          {PERMS.map(([k, label]) => (
            <label key={k} className="flex items-center gap-1 text-sm">
              <input
                type="checkbox"
                checked={f.perms.includes(k)}
                onChange={(e) => setF({ ...f, perms: e.target.checked ? [...f.perms, k] : f.perms.filter((x) => x !== k) })}
              />
              {label}
            </label>
          ))}
        </div>
        <div className="mt-3">
          <Button
            disabled={!f.slug || !f.name || !f.base_url}
            onClick={() =>
              guard(async () => {
                await api.post("/applications", { slug: f.slug, name: f.name, base_url: f.base_url, granted_permissions: f.perms });
                setF({ slug: "", name: "", base_url: "", perms: ["browser_read"] });
              })
            }
          >
            Register
          </Button>
        </div>
      </Card>
    </>
  );
}
