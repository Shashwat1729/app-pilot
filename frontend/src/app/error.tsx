"use client";

export default function GlobalError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div
      role="alert"
      className="mx-auto mt-16 max-w-lg rounded border border-red-300 bg-red-50 p-4 text-sm text-red-900 dark:border-red-900 dark:bg-red-950 dark:text-red-100"
    >
      <h1 className="mb-1 text-base font-semibold">Something went wrong on this page</h1>
      <p className="mb-3 break-words">{error.message || "Unexpected error"}</p>
      <button className="rounded bg-red-700 px-3 py-1 text-white" onClick={reset}>
        Try again
      </button>
    </div>
  );
}
