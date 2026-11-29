export const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
const V1 = `${API_BASE}/api/v1`;

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details: unknown = {},
  ) {
    super(message);
  }
}

function token(): string | null {
  try {
    return window.localStorage.getItem("apppilot.token");
  } catch {
    return null;
  }
}
export function setToken(t: string | null) {
  try {
    if (t) window.localStorage.setItem("apppilot.token", t);
    else window.localStorage.removeItem("apppilot.token");
  } catch {
    /* storage unavailable */
  }
}
export const hasToken = () => !!token();

async function req<T>(method: string, path: string, body?: unknown, extra: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(extra.headers as Record<string, string>) };
  const t = token();
  if (t) headers.Authorization = `Bearer ${t}`;
  let payload: BodyInit | undefined;
  if (body instanceof Blob || body instanceof ArrayBuffer) payload = body as BodyInit;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let r: Response;
  try {
    r = await fetch(`${V1}${path}`, { ...extra, method, headers, body: payload });
  } catch {
    throw new ApiError(0, "unreachable", `Cannot reach the AppPilot API at ${API_BASE}. Is the backend running?`);
  }
  if (r.status === 204) return undefined as T;
  const ct = r.headers.get("content-type") ?? "";
  if (!r.ok) {
    const j = ct.includes("json") ? await r.json().catch(() => ({})) : {};
    const e = j.error ?? {};
    throw new ApiError(r.status, e.code ?? "error", e.message ?? j.detail ?? r.statusText, e.details);
  }
  return (ct.includes("json") ? r.json() : r.blob()) as Promise<T>;
}

export const api = {
  get: <T>(p: string) => req<T>("GET", p),
  post: <T>(p: string, b?: unknown, headers?: Record<string, string>) => req<T>("POST", p, b ?? {}, { headers }),
  put: <T>(p: string, b?: unknown) => req<T>("PUT", p, b ?? {}),
  patch: <T>(p: string, b?: unknown) => req<T>("PATCH", p, b ?? {}),
  del: <T>(p: string) => req<T>("DELETE", p),
  raw: <T>(p: string, bytes: Blob) => req<T>("POST", p, bytes),
  url: (p: string) => `${V1}${p}`,
};

export type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

export interface Version {
  id: string;
  version: string;
  status: string;
  change_description: string;
  created_by: string;
  approved_by: string | null;
  created_at: string;
  runs: number;
  successes: number;
  verified_successes: number;
  avg_duration_ms: number | null;
  verified_rate: number | null;
  imported_from: string | null;
  spec?: Json;
  validation?: Json;
  tests?: Json[];
}
export interface SkillSummary {
  slug: string;
  name: string;
  description: string;
  enabled: boolean;
  active_version_id: string | null;
  current: Version | null;
  applications: string[];
  permissions: string[];
  inputs: string[];
  outputs: string[];
  steps: number;
  versions?: Version[];
}
export interface Task {
  id: string;
  request: string;
  state: string;
  application: string | null;
  skill_version_id: string | null;
  plan: Json | null;
  inputs: Json;
  missing_inputs: string[];
  outputs: Json;
  report: Json;
  error: string | null;
  error_class: string | null;
  created_at: string;
  updated_at: string;
}
export interface Approval {
  id: string;
  kind: string;
  subject_id: string;
  status: string;
  summary: string;
  details: Json;
  created_at: string;
}
export interface AppRow {
  id: string;
  slug: string;
  name: string;
  base_url: string;
  allowed_domains: string[];
  granted_permissions: string[];
  profile: Json;
  is_demo: boolean;
}

export const TERMINAL = ["COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT", "VERIFICATION_FAILED"];
export const fmtMs = (n?: number | null) => (n == null ? "—" : n < 1000 ? `${n} ms` : `${(n / 1000).toFixed(1)} s`);
export const fmtPct = (n?: number | null) => (n == null ? "—" : `${Math.round(n * 100)}%`);
export const fmtDate = (s?: string | null) => (s ? new Date(s).toLocaleString() : "—");
