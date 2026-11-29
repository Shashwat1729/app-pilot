"use client";
import { useState } from "react";
import TaskPanel from "@/components/TaskPanel";
import { Badge, Button, Card, ErrorBox, PageTitle, inputCls } from "@/components/ui";
import { api, ApiError, Json, Task } from "@/lib/api";
import { useQueryParam } from "@/lib/hooks";

export default function Assistant() {
  const [taskId, setTaskId] = useQueryParam("task");
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<Json[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const guard = async (f: () => Promise<void>) => {
    setErr(null);
    try {
      await f();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <>
      <PageTitle title="Assistant" sub="Describe what you want in plain language. AppPilot only runs skills that were demonstrated, tested and approved." />
      <Card>
        <textarea
          className={`${inputCls} h-24`}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setPreview(null);
          }}
          aria-label="Task request"
          placeholder={'e.g. Process the enquiry for Daniel Okafor, category Technical, status In progress, with the note "Escalated to tier 2"'}
        />
        <div className="mt-2 flex gap-2">
          <Button
            disabled={text.trim().length < 3}
            onClick={() =>
              guard(async () => {
                const t = await api.post<Task>("/tasks", { request: text });
                setTaskId(t.id);
              })
            }
          >
            Run
          </Button>
          <Button
            variant="ghost"
            disabled={text.trim().length < 3}
            onClick={() => guard(async () => setPreview((await api.post<{ results: Json[] }>("/tasks/match", { request: text })).results))}
          >
            Why this skill? (preview)
          </Button>
        </div>
        <div className="mt-2">
          <ErrorBox error={err} />
        </div>
        {preview && (
          <div className="mt-3 space-y-2" aria-live="polite">
            {preview.length === 0 && <p className="text-sm text-zinc-500">No active skill matches. Nothing would be executed — teach one on the Learn page.</p>}
            {preview.map((r) => (
              <div key={r.skill} className="rounded-md border border-zinc-200 p-2 text-sm dark:border-zinc-800">
                <b>{r.skill}</b> <Badge tone={r.relevant ? "green" : "amber"}>{r.relevant ? "relevant" : "below relevance floor"}</Badge> score{" "}
                {Number(r.score).toFixed(2)}
                <div className="mt-1 text-xs text-zinc-500">
                  {Object.entries(r.components as Json)
                    .map(([k, v]) => `${k} ${Number(v).toFixed(2)}`)
                    .join(" · ")}
                </div>
                <div className="text-xs text-zinc-500">{r.explanation}</div>
              </div>
            ))}
          </div>
        )}
      </Card>
      {taskId && (
        <div className="mt-4">
          <TaskPanel key={taskId} taskId={taskId} />
        </div>
      )}
    </>
  );
}
