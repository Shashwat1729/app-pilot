"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";

export function useAsync<T>(fn: () => Promise<T>, deps: unknown[] = [], pollMs?: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const fnRef = useRef(fn);
  useEffect(() => {
    fnRef.current = fn;
  });
  const latest = useRef(0);
  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    const seq = ++latest.current;
    try {
      const result = await fnRef.current();
      if (seq !== latest.current) return; // superseded by a newer request
      setData(result);
      setError(null);
    } catch (e) {
      if (seq === latest.current) setError(e instanceof ApiError ? e : new ApiError(0, "error", String(e)));
    } finally {
      if (seq === latest.current) setLoading(false);
    }
  }, []);
  // Data-fetch on mount/deps change: the async load sets state after the request resolves.
  /* eslint-disable react-hooks/exhaustive-deps, react-hooks/set-state-in-effect */
  useEffect(() => {
    void load();
  }, deps);
  /* eslint-enable react-hooks/exhaustive-deps, react-hooks/set-state-in-effect */
  useEffect(() => {
    if (!pollMs) return;
    const t = setInterval(() => void load(true), pollMs);
    return () => clearInterval(t);
  }, [pollMs, load]);
  return { data, error, loading, reload: () => load(true) };
}

// Next's <Link> navigates with history.pushState, which fires no event; announce it so query-param views stay in sync.
if (typeof window !== "undefined" && !(window as unknown as { __apNav?: boolean }).__apNav) {
  (window as unknown as { __apNav?: boolean }).__apNav = true;
  for (const m of ["pushState", "replaceState"] as const) {
    const orig = window.history[m].bind(window.history);
    window.history[m] = (...a: Parameters<History["pushState"]>) => {
      orig(...a);
      window.dispatchEvent(new Event("apppilot:locationchange"));
    };
  }
}

export function useQueryParam(name: string): [string | null, (v: string | null) => void] {
  const [v, setV] = useState<string | null>(null);
  useEffect(() => {
    const read = () => setV(new URLSearchParams(window.location.search).get(name));
    read();
    window.addEventListener("popstate", read);
    window.addEventListener("apppilot:locationchange", read);
    return () => {
      window.removeEventListener("popstate", read);
      window.removeEventListener("apppilot:locationchange", read);
    };
  }, [name]);
  const set = (nv: string | null) => {
    const u = new URL(window.location.href);
    if (nv) u.searchParams.set(name, nv);
    else u.searchParams.delete(name);
    window.history.pushState({}, "", u);
    setV(nv);
  };
  return [v, set];
}
