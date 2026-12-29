"""FastAPI application factory (ADR 0006 §2).

The app hosts the incident graph in-process. Its lifespan enters a
``runtime_factory`` — :func:`~sentinel.api.runtime.build_runtime` in
production, or a fake-backed context manager in the "no-LLM" integration tests
— stores the resulting runtime on ``app.state``, and flips readiness once the
startup resume-scan (inside the factory) has completed.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from secrets import compare_digest

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from sentinel.api.auth import OidcValidator
from sentinel.api.dependencies import alert_webhook_auth, require_viewer
from sentinel.api.routes import (
    alerts,
    approvals,
    health,
    identity,
    incidents,
    llm_usage,
    write_gate,
)
from sentinel.api.runtime import IncidentRuntime, build_runtime
from sentinel.config import Settings, get_settings
from sentinel.metrics import METRICS_CONTENT_TYPE

RuntimeFactory = Callable[[Settings], AbstractAsyncContextManager[IncidentRuntime]]


def create_app(
    *, settings: Settings | None = None, runtime_factory: RuntimeFactory = build_runtime
) -> FastAPI:
    resolved = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with runtime_factory(resolved) as runtime:
            app.state.runtime = runtime
            app.state.settings = resolved
            app.state.ready = True
            try:
                yield
            finally:
                app.state.ready = False

    app = FastAPI(title="Project Sentinel", version="1.0.0", lifespan=lifespan)

    @app.get("/metrics", include_in_schema=False)
    async def metrics(request: Request) -> Response:
        token = resolved.metrics_bearer_token
        if token is None:
            return Response(status_code=404)
        supplied = request.headers.get("authorization", "")
        expected = f"Bearer {token.get_secret_value()}"
        if not compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        runtime = getattr(request.app.state, "runtime", None)
        if runtime is None:
            return Response(status_code=503)
        return Response(
            content=runtime.metrics.render(serving=runtime.serving),
            headers={"Content-Type": METRICS_CONTENT_TYPE, "Cache-Control": "no-store"},
        )

    @app.middleware("http")
    async def require_active(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not request.url.path.startswith("/v1/"):
            return await call_next(request)
        runtime = getattr(request.app.state, "runtime", None)
        if runtime is None or not runtime.admit_request():
            return JSONResponse(status_code=503, content={"detail": "instance is not active"})
        try:
            return await call_next(request)
        finally:
            runtime.release_request()

    # The OIDC validator (ADR 0017): built once from settings, read by the auth
    # dependency. None when OIDC is unconfigured → operator routes fail closed.
    app.state.oidc_validator = OidcValidator.from_settings(resolved)
    # Operator routes require an OIDC bearer token; every one needs at least the
    # viewer role, and write routes additionally require operator (per route).
    # The machine webhook uses a shared bearer token instead (ADR 0008); health
    # is open.
    viewer_auth = [Depends(require_viewer)]
    app.include_router(health.router)
    app.include_router(identity.router, prefix="/v1")
    app.include_router(alerts.router, prefix="/v1", dependencies=[Depends(alert_webhook_auth)])
    app.include_router(incidents.router, prefix="/v1", dependencies=viewer_auth)
    app.include_router(approvals.router, prefix="/v1", dependencies=viewer_auth)
    app.include_router(write_gate.router, prefix="/v1", dependencies=viewer_auth)
    app.include_router(llm_usage.router, prefix="/v1", dependencies=viewer_auth)
    return app
