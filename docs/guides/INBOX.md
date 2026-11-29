# Inbox: turn a folder of photos or a spreadsheet into entries on any form you have taught

You teach a web form once (one demonstration, see QUICKSTART). After that a folder can feed it: receipt photos, or a CSV with a header row. Run it by hand, from cron / Task Scheduler, or on a timer (`--every 300`).

```bash
cd backend && uv sync --extra ocr                 # local OCR (RapidOCR); no API key, nothing is uploaded
uv run uvicorn apppilot.api.app:create_app --factory --port 8000   # in one terminal
curl -X POST localhost:8000/api/v1/demo/bootstrap-expenses         # teaches the bundled expense form
uv run python ../scripts/run_inbox.py --folder ~/receipts --api http://127.0.0.1:8000 --dry-run   # preview, submits nothing
uv run python ../scripts/run_inbox.py --folder ~/receipts --api http://127.0.0.1:8000             # for real
uv run python ../scripts/run_inbox.py --folder ~/receipts --api http://127.0.0.1:8000 --every 300 # keep watching
```

Needs `--token` (or `$APPPILOT_TOKEN`) when the backend runs with `AUTH_MODE=token`. CSV columns: `merchant,date,amount[,category]`; amounts like `$12.50` and ISO dates are accepted, anything else is parked. Photos: PNG/JPG/WebP/BMP (HEIC and PDF are reported as unsupported, not skipped silently).

Optional: `--moss-categories` (billable, so it also needs `--yes-spend-credits`) asks Moss Inference to suggest a category (from the merchant name only) when the keyword rules do not recognise the merchant. Needs `MOSS_PROJECT_ID` and `MOSS_PROJECT_KEY` in `.env`.

## Guarantees
* **Once only.** Each file (SHA-256) or CSV row is recorded in `.inbox-ledger.json` inside the inbox folder; a second run submits nothing new. A re-photographed receipt with the same merchant, date and amount is parked as a possible duplicate.
* **Unfinished is not retried.** The ledger records PENDING before a request is sent. A crash, a timeout, or any task state other than COMPLETED leaves the item as PENDING/UNCERTAIN and it is reported for a person to check; remove its entry from the ledger to retry. Run one inbox process per folder (the ledger has no lock).
* **No guessing.** Ambiguous dates, a missing total or date, low OCR confidence, or amounts that do not add up become `NEEDS_REVIEW` with the reason. Nothing uncertain is typed into a form. A parked item is listed on every cycle but not read again (no repeat OCR or category call) until its file or row changes; remove its ledger entry to force another read. A photo parked only because OCR was not installed is read again.
* **Same safety as every skill.** Each entry is a normal task: skill matching, deterministic steps, risk gate, independent verification in a fresh browser.

## Other things this pattern fits
Any form you can demonstrate once: a timesheet from a spreadsheet, class-attendance rows into a school portal, a hobby-club membership list, medical-claim photos into an insurer's form. Only the bundled expense form is tested; the rest are untested ideas, not claims.

See `experiments/documents/RESULTS.md` for measured accuracy and its limits.
