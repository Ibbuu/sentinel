"""FastAPI application factory (ADR 0006 §2).

The app hosts the incident graph in-process. Its lifespan enters a
``runtime_factory`` — :func:`~sentinel.api.runtime.build_runtime` in
production, or a fake-backed context manager in the "no-LLM" integration tests
— stores the resulting runtime on ``app.state``, and flips readiness once the
startup resume-scan (inside the factory) has completed.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import Depends, FastAPI

from sentinel.api.dependencies import alert_webhook_auth, operator
from sentinel.api.routes import alerts, approvals, health, incidents
from sentinel.api.runtime import IncidentRuntime, build_runtime
from sentinel.config import Settings, get_settings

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
    # Operator routes require X-Sentinel-Operator (design §7); the machine
    # webhook uses a shared bearer token instead (ADR 0008); health is open.
    operator_auth = [Depends(operator)]
    app.include_router(health.router)
    app.include_router(alerts.router, prefix="/v1", dependencies=[Depends(alert_webhook_auth)])
    app.include_router(incidents.router, prefix="/v1", dependencies=operator_auth)
    app.include_router(approvals.router, prefix="/v1", dependencies=operator_auth)
    return app
