"""Production entrypoint: ``uvicorn sentinel.api.main:app`` (or ``python -m``).

The app is built with the default production runtime factory, so importing
this module constructs no runtime — that happens in the lifespan on startup.
"""

from sentinel.api.app import create_app

app = create_app()


def main() -> None:
    import asyncio
    import sys

    import uvicorn

    from sentinel.config import get_settings

    # async psycopg (SQLAlchemy engine + AsyncPostgresSaver) cannot run on
    # Windows' default ProactorEventLoop; the API runs locally (ADR 0006
    # decision 1), so select the compatible loop there. No-op off Windows.
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    settings = get_settings()
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104
        port=8000,
        log_level=settings.log_level.lower(),
        loop="asyncio",
    )


if __name__ == "__main__":
    main()
