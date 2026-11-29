"use client";
import { ReactNode, useState } from "react";
import { ApiError } from "@/lib/api";

const TONES: Record<string, string> = {
  green: "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300",
  red: "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300",
  amber: "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300",
  blue: "bg-blue-100 text-blue-800 dark:bg-blue-900/40 dark:text-blue-300",
  gray: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300",
};
const STATE_TONE: Record<string, string> = {
  COMPLETED: "green",
  ACTIVE: "green",
  APPROVED: "green",
  TESTED: "blue",
  VERIFIED: "green",
  PASSED: "green",
  SUCCEEDED: "green",
  FAILED: "red",
  VERIFICATION_FAILED: "red",
  REJECTED: "red",
  TIMED_OUT: "red",
  CANCELLED: "gray",
  DISABLED: "gray",
  DEPRECATED: "gray",
  WAITING_FOR_INPUT: "amber",
  WAITING_FOR_APPROVAL: "amber",
  NEEDS_INTERVENTION: "amber",
  PENDING: "amber",
  DRAFT: "gray",
  RUNNING: "blue",
  VERIFYING: "blue",
  VALIDATING: "blue",
  PLANNING: "blue",
  QUEUED: "blue",
};
export const Badge = ({ children, tone }: { children: ReactNode; tone?: string }) => (
  <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${TONES[tone ?? "gray"]}`}>{children}</span>
);
export const StateBadge = ({ state }: { state: string }) => <Badge tone={STATE_TONE[state] ?? "gray"}>{state.replaceAll("_", " ").toLowerCase()}</Badge>;
export const RiskBadge = ({ risk }: { risk: string }) => (
  <Badge tone={risk === "HIGH" ? "red" : risk === "MEDIUM" ? "amber" : "green"}>{risk.toLowerCase()} risk</Badge>
);

export const Card = ({ title, children, actions, className = "" }: { title?: ReactNode; children: ReactNode; actions?: ReactNode; className?: string }) => (
  <section className={`rounded-xl border border-zinc-200 bg-white p-4 shadow-sm dark:border-zinc-800 dark:bg-zinc-900 ${className}`}>
    {(title || actions) && (
      <header className="mb-3 flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">{title}</h2>
        <div className="flex gap-2">{actions}</div>
      </header>
    )}
    {children}
  </section>
);

export function Button({
  children,
  onClick,
  variant = "primary",
  disabled,
  type = "button",
  title,
  confirm,
}: {
  confirm?: string;
  children: ReactNode;
  onClick?: () => void | Promise<void>;
  variant?: "primary" | "ghost" | "danger";
  disabled?: boolean;
  type?: "button" | "submit";
  title?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const cls = {
    primary: "bg-indigo-600 text-white hover:bg-indigo-500",
    ghost: "border border-zinc-300 hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800",
    danger: "bg-red-600 text-white hover:bg-red-500",
  }[variant];
  return (
    <span className="inline-flex flex-col items-start gap-1">
      <button
        type={type}
        title={title}
        disabled={disabled || busy}
        className={`rounded-md px-3 py-1.5 text-sm font-medium disabled:opacity-50 ${cls}`}
        onClick={async () => {
          if (!onClick) return;
          if (confirm && !window.confirm(confirm)) return;
          setBusy(true);
          setErr(null);
          try {
            await onClick();
          } catch (e) {
            // Callers that do not handle errors themselves must not fail silently or leave an unhandled rejection.
            setErr(e instanceof Error ? e.message : String(e));
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "…" : children}
      </button>
      {err && (
        <span role="alert" className="max-w-xs text-xs text-red-700 dark:text-red-300">
          {err}
        </span>
      )}
    </span>
  );
}

export const ErrorBox = ({ error }: { error: ApiError | Error | string | null }) =>
  error ? (
    <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-200">
      {typeof error === "string" ? error : error.message}
    </div>
  ) : null;

export const Empty = ({ children }: { children: ReactNode }) => <p className="py-6 text-center text-sm text-zinc-500">{children}</p>;
export const Spinner = () => (
  <p className="py-6 text-center text-sm text-zinc-500" aria-busy>
    Loading…
  </p>
);
export const PageTitle = ({ title, sub, actions }: { title: string; sub?: string; actions?: ReactNode }) => (
  <div className="mb-5 flex items-start justify-between gap-3">
    <div>
      <h1 className="text-xl font-semibold">{title}</h1>
      {sub && <p className="text-sm text-zinc-500">{sub}</p>}
    </div>
    <div className="flex gap-2">{actions}</div>
  </div>
);
export const Field = ({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) => (
  <label className="block text-sm">
    <span className="mb-1 block font-medium">{label}</span>
    {children}
    {hint && <span className="mt-1 block text-xs text-zinc-500">{hint}</span>}
  </label>
);
export const inputCls = "w-full rounded-md border border-zinc-300 bg-white px-2 py-1.5 text-sm dark:border-zinc-700 dark:bg-zinc-950";
export const Code = ({ value }: { value: unknown }) => (
  <pre className="max-h-96 overflow-auto rounded-md bg-zinc-100 p-3 text-xs dark:bg-zinc-950">
    {typeof value === "string" ? value : JSON.stringify(value, null, 2)}
  </pre>
);
export const Stat = ({ label, value, sub }: { label: string; value: ReactNode; sub?: string }) => (
  <div className="rounded-xl border border-zinc-200 p-4 dark:border-zinc-800">
    <div className="text-xs text-zinc-500">{label}</div>
    <div className="mt-1 text-2xl font-semibold">{value}</div>
    {sub && <div className="text-xs text-zinc-500">{sub}</div>}
  </div>
);
