"use client";
import { useRef, useState } from "react";
import Link from "next/link";
import { Badge, Button, Card, Code, ErrorBox, PageTitle, RiskBadge } from "@/components/ui";
import { api, ApiError, Json } from "@/lib/api";

export default function Discover() {
  const file = useRef<HTMLInputElement>(null);
  const [res, setRes] = useState<Json | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const upload = async () => {
    const f = file.current?.files?.[0];
    if (!f) return;
    setErr(null);
    setRes(null);
    try {
      setRes(await api.raw<Json>("/skills/import", f));
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <>
      <PageTitle title="Discover" sub="Local import and export of .skill packages. No remote marketplace exists yet." />
      <Card title="Import a .skill package">
        <p className="mb-3 text-sm text-zinc-600">
          Packages are untrusted. Import only creates a <b>draft</b> and a pending approval; nothing runs until you review the permissions, validate it in a
          sandbox and approve it. Integrity hashes are checked and unsafe archives are rejected.
        </p>
        <input ref={file} type="file" accept=".skill,.zip" aria-label="Skill package" className="text-sm" />
        <div className="mt-3">
          <Button onClick={upload}>Inspect &amp; import as draft</Button>
        </div>
        <div className="mt-3">
          <ErrorBox error={err} />
        </div>
        {res && (
          <div className="mt-3 space-y-2 text-sm">
            <p>
              <Badge tone="green">imported as draft</Badge> v{res.version.version} · integrity {res.inspection.integrity_ok ? "OK" : "FAILED"} · author{" "}
              {res.inspection.author ?? "unknown"}
            </p>
            <p>
              Requested permissions:{" "}
              {res.inspection.permissions?.map((p: string) => (
                <Badge key={p} tone="amber">
                  {p}
                </Badge>
              ))}{" "}
              max risk <RiskBadge risk={res.inspection.max_risk ?? "LOW"} />
            </p>
            <p>
              Signature:{" "}
              {!res.inspection.signed ? (
                <Badge tone="amber">unsigned</Badge>
              ) : !res.inspection.signature_valid ? (
                <Badge tone="red">INVALID</Badge>
              ) : res.inspection.signer_trusted ? (
                <Badge tone="green">valid, trusted key</Badge>
              ) : (
                <Badge tone="amber">valid, unknown key</Badge>
              )}{" "}
              {res.inspection.signer_fingerprint && <span className="font-mono text-xs">{res.inspection.signer_fingerprint}</span>} — a signature shows which
              key produced the package, not who that key belongs to. Review is still required.
            </p>
            <p>
              {res.next}{" "}
              <Link className="text-indigo-600" href="/skills">
                Open Skills →
              </Link>
            </p>
            <details>
              <summary className="cursor-pointer text-xs text-zinc-500">Inspection report</summary>
              <Code value={res.inspection} />
            </details>
          </div>
        )}
      </Card>
      <Card title="Export" className="mt-4">
        <p className="text-sm text-zinc-600">
          Open any tested or approved skill on the{" "}
          <Link className="text-indigo-600" href="/skills">
            Skills
          </Link>{" "}
          page and choose <b>Export .skill</b>. Recorded secrets are redacted before export.
        </p>
      </Card>
      <Card title="Community registry" className="mt-4">
        <p className="text-sm text-zinc-500">
          Not available. A shared registry is on the roadmap and would require signing and moderation before any remote skill could be trusted.
        </p>
      </Card>
    </>
  );
}
