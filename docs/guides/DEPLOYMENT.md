# Deployment guide
**Status:** both images were built and run by the author (Docker 29.1.3): the backend container reported healthy and the demo bootstrap passed independent verification inside it; the frontend container served its pages. Building revealed and fixed a missing `libatomic1`. The one-shot `docker compose up --build` was later run end to end once; allow several GB of free memory and report problems in an issue.

## Docker Compose
```bash
cp .env.example .env
docker compose up --build        # backend :8000, frontend :3000, both bound to 127.0.0.1
```
Data (SQLite, artifacts) is in the `appilot-data` volume. Headed browser-mode *recording* cannot work in a container; use guided demonstrations or run the backend on the host to record.

## Production checklist
* `APP_ENV=production` (refuses `AUTH_MODE=local`) and `AUTH_MODE=token` with `BOOTSTRAP_ADMIN_TOKEN` set to a long random value; create member tokens through `/api/v1/tokens` and distribute them individually.
* Set `SECRETS_KEY` (Fernet) explicitly and back it up; losing it makes stored credentials unreadable.
* Put TLS in front (reverse proxy). Set `CORS_ORIGINS` to your UI origin and rebuild the frontend with `NEXT_PUBLIC_API_URL`.
* SQLite is single-process; run **one** backend worker. Run `alembic upgrade head` rather than relying on `AUTO_CREATE_SCHEMA`.
* Set `TRUSTED_HOSTS` (comma-separated or JSON list; localhost, 127.0.0.1 and the `PUBLIC_BASE_URL` host are always allowed) to the host names clients use to reach the API (requests with any other `Host` header are refused). `APP_ENV=production` also requires `AUTH_MODE=token` and `DEMO_APPS_ENABLED=false`.
* Register only the applications you intend and grant the minimum permissions and domains per application. Disable demo apps with `DEMO_APPS_ENABLED=false`.
* The audit log is hash-chained; `GET /api/v1/audit` returns `chain_valid`.
