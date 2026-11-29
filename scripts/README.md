# Scripts

Run from the repository root unless the file's first lines say otherwise. **Spends credits** means a live Moss call; those scripts refuse to run without `--yes-spend-credits`.

## Everyday (free, no key)

`dev.py` follows your `.env`, so Moss features you enabled there stay on. The two free recorders force every Moss feature off.

| Script | Does |
|---|---|
| `dev.py` | Starts backend and frontend together |
| `ci_local.sh` | The CI checks in Docker on your machine |
| `export_schema.py` | Regenerates the skill JSON schema |
| `licenses.py` | Lists Python dependency licences |
| `screenshots.py` | Retakes `docs/screenshots/` from the running app |
| `record_teach_and_use.py` | Records the teach-once demo |
| `moss_tasks_analyze.py` | Recomputes the Tasks findings from saved logs |

## Receipt inbox

| Script | Does |
|---|---|
| `run_inbox.py` | Enters new receipts from a folder. The optional Moss category helper needs a key and `--yes-spend-credits` |

## Live Moss (spends credits)

| Script | Does |
|---|---|
| `record_showcase.py` | Records the routing, comparison and receipt demos |
| `moss_tasks_eval.py` | Tasks API against known answers, plus limit, cancel and error probes |
| `moss_live_inference_tasks.py` | First guarded Inference and Tasks run |
| `moss_live_check.py` | One retrieval check |
| `moss_live_concurrency.py` | Small burst and rate-limit probe |
| `moss_live_retry_check.py` | Client recovery from real 429 replies |
| `moss_live_long_task.py` | Two longer Tasks runs with caps |
| `moss_live_vision_probe.py` | One image sent to `moss/fastlane-1` (documented as text-only) |
