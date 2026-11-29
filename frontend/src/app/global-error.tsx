"use client";

// Last-resort boundary: replaces the root layout when the layout itself fails, so it must render <html>.
export default function RootError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <html lang="en">
      <body style={{ fontFamily: "system-ui, sans-serif", padding: "4rem 1rem" }}>
        <div role="alert" style={{ maxWidth: 520, margin: "0 auto", border: "1px solid #fca5a5", background: "#fef2f2", padding: 16, borderRadius: 6 }}>
          <h1 style={{ fontSize: 18, margin: "0 0 4px" }}>AppPilot hit an unexpected error</h1>
          <p style={{ margin: "0 0 12px", wordBreak: "break-word" }}>{error.message || "Unexpected error"}</p>
          <button onClick={reset} style={{ background: "#b91c1c", color: "white", border: 0, padding: "4px 12px", borderRadius: 4 }}>
            Try again
          </button>
        </div>
      </body>
    </html>
  );
}
