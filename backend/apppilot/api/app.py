"""FastAPI application factory. Wiring (providers, DB, runtime) happens here, never in core logic."""
from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from apppilot.api import routes_learn, routes_misc, routes_skills, routes_tasks
from apppilot.api.deps import Ctx, RateLimiter, Services
from apppilot.core.config import Settings, get_settings
from apppilot.core.errors import AppPilotError
from apppilot.core.logging import configure_logging
from apppilot.core.util import utcnow
from apppilot.db import models as m
from apppilot.db.session import create_all, make_engine, make_sessionmaker
from apppilot.embeddings.local import build_embedder
from apppilot.execution.playwright_provider import PlaywrightProvider
from apppilot.inference.moss import MossInferenceProvider
from apppilot.inference.moss_router import MossSkillRouter
from apppilot.learning.demo_seed import seed_demo_apps
from apppilot.observation.browser import BrowserRuntime
from apppilot.orchestrator.service import Orchestrator
from apppilot.providers.moss import build_retrieval
from apppilot.providers.moss_http import MossHttp
from apppilot.providers.moss_tasks import MossTasksProvider
from apppilot.security.secrets import SecretBox
from apppilot.verification.engine import Verifier

log = structlog.get_logger()
LOCAL_WS_NAME = "Local workspace"


def create_app(settings: Settings | None = None) -> FastAPI:
    st = settings or get_settings()
    configure_logging(st.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        st.data_dir.mkdir(parents=True, exist_ok=True)
        engine = make_engine(st.database_url)
        if st.auto_create_schema:
            await create_all(engine)
        sm = make_sessionmaker(engine)
        runtime = BrowserRuntime(headless=st.browser_headless, slow_mo_ms=st.browser_slow_mo_ms, video_dir=st.browser_video_dir)
        provider = PlaywrightProvider(runtime, st.artifacts_dir)
        moss_http = None
        if st.moss_project_id and st.moss_project_key and (st.moss_retrieval_enabled or st.moss_inference_enabled or st.moss_tasks_enabled or st.moss_routing_enabled):
            moss_http = MossHttp(st.moss_project_id, st.moss_project_key.get_secret_value())
        moss_inference = MossInferenceProvider(moss_http, model=st.moss_inference_model) if moss_http and st.moss_inference_enabled else None
        verifier = Verifier(runtime, inference=moss_inference)  # the semantic check uses the configured inference provider (Moss when on)
        orch = Orchestrator(sm, provider, verifier, default_timeout_s=st.task_timeout_s, headless=None, trace_dir=st.data_dir / "traces",
                            embedder=build_embedder(st.embedding_model),
                            router=MossSkillRouter(moss_http, model=st.moss_routing_model) if moss_http and st.moss_routing_enabled else None,
                            secrets=SecretBox.from_settings(st), max_steps=st.max_task_steps, moss_budget_usd=st.moss_budget_usd, external_memory=build_retrieval(st.moss_project_id, st.moss_project_key.get_secret_value() if st.moss_project_key else None, st.moss_index_name, st.moss_top_k) if st.moss_retrieval_enabled else None)
        services = Services(settings=st, engine=engine, sm=sm, runtime=runtime, provider=provider, verifier=verifier, orchestrator=orch,
                            secrets=SecretBox.from_settings(st), limiter=RateLimiter(st.rate_limit_per_minute),
                            moss_inference=moss_inference,
                            moss_tasks=MossTasksProvider(moss_http, model=st.moss_tasks_model, max_cost_usd=st.moss_task_max_cost_usd) if moss_http and st.moss_tasks_enabled else None)
        async with sm() as db:
            ws = (await db.execute(select(m.Workspace).order_by(m.Workspace.created_at))).scalars().first()
            if ws is None:
                ws = m.Workspace(name=LOCAL_WS_NAME)
                db.add(ws)
                await db.flush()
            user = (await db.execute(select(m.User).where(m.User.workspace_id == ws.id, m.User.role == "admin").order_by(m.User.created_at))).scalars().first()
            if user is None:
                user = m.User(workspace_id=ws.id, name="local-admin", role="admin")
                db.add(user)
                await db.flush()
            # The bootstrap token lives exactly as long as the configuration says: it is (re)activated while BOOTSTRAP_ADMIN_TOKEN
            # is set (expiring after BOOTSTRAP_TOKEN_TTL_DAYS when that is > 0) and revoked as soon as the variable is removed.
            now = utcnow()
            digest = hashlib.sha256(st.bootstrap_admin_token.get_secret_value().encode()).hexdigest() if st.bootstrap_admin_token else None
            for tok in (await db.execute(select(m.ApiToken).where(m.ApiToken.label == "bootstrap"))).scalars().all():
                if tok.token_hash != digest and not tok.revoked_at:
                    tok.revoked_at = now
            if digest:
                existing = (await db.execute(select(m.ApiToken).where(m.ApiToken.token_hash == digest))).scalar_one_or_none()
                expires = now + timedelta(days=st.bootstrap_token_ttl_days) if st.bootstrap_token_ttl_days > 0 else None
                if existing is None:
                    db.add(m.ApiToken(user_id=user.id, token_hash=digest, label="bootstrap", expires_at=expires))
                else:
                    existing.revoked_at, existing.expires_at = None, expires
            if st.demo_apps_enabled:
                await seed_demo_apps(db, ws.id, st.public_base_url)
            await db.commit()
            services.local_ctx = Ctx(ws=ws.id, user=user.id, role="admin")
        async with sm() as db:  # recorder sessions live in memory only: a RECORDING row left by a previous process can never finish
            for dm in (await db.execute(select(m.Demonstration).where(m.Demonstration.status == "RECORDING"))).scalars().all():
                dm.status = "ABANDONED"
            await db.commit()
        recovered = await orch.recover()
        if recovered:
            log.warning("startup.recovered_tasks", count=recovered)
        app.state.svc = services
        try:
            yield
        finally:
            await orch.shutdown()
            for _rec, sess in list(services.recordings.values()):
                with contextlib.suppress(Exception):  # best-effort cleanup at shutdown
                    await sess.close()
            if moss_http:
                await moss_http.aclose()
            await runtime.shutdown()
            await engine.dispose()

    app = FastAPI(title="AppPilot", version="0.1.0", description="Learning and skill-acquisition platform for AI agents.", lifespan=lifespan)
    hosts = {*st.trusted_hosts, "localhost", "127.0.0.1", urlparse(st.public_base_url).hostname or ""} - {""}
    if st.app_env == "test":
        hosts.add("testserver")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=sorted(hosts))
    app.add_middleware(CORSMiddleware, allow_origins=st.cors_origins, allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], allow_headers=["Authorization", "Content-Type", "Idempotency-Key"])

    @app.middleware("http")
    async def _origin_guard(request: Request, call_next: Any) -> Any:
        """Browsers always send Origin on cross-site POSTs. In local (token-less) mode this stops any web page the user
        happens to visit from driving the local API (CSRF / DNS rebinding); non-browser clients send no Origin."""
        origin = request.headers.get("origin")
        if origin and request.method not in {"GET", "HEAD", "OPTIONS"} and origin not in st.cors_origins and origin != f"{request.url.scheme}://{request.headers.get('host', '')}":
            return JSONResponse({"error": {"code": "forbidden_origin", "message": "cross-origin request refused"}}, status_code=403)
        return await call_next(request)

    @app.exception_handler(AppPilotError)
    async def _apperr(_: Request, e: AppPilotError) -> JSONResponse:
        return JSONResponse(e.to_dict(), status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def _val(_: Request, e: RequestValidationError) -> JSONResponse:
        errs = [{"loc": list(x["loc"]), "msg": x["msg"]} for x in e.errors()]
        return JSONResponse({"error": {"code": "validation_failed", "message": "invalid request", "details": {"errors": errs}}}, status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, e: Exception) -> JSONResponse:
        log.error("unhandled", error=str(e), exc_info=True)
        return JSONResponse({"error": {"code": "internal_error", "message": "internal server error", "details": {}}}, status_code=500)

    app.include_router(routes_misc.health)
    for r in (routes_tasks.router, routes_skills.router, routes_learn.router, routes_misc.router):
        app.include_router(r, prefix="/api/v1")
    if st.demo_apps_enabled:
        from demo_apps.app import router as demo_router
        app.include_router(demo_router)
    return app


