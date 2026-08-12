"""Production entrypoint: ``uvicorn sentinel.api.main:app`` (or ``python -m``).

The app is built with the default production runtime factory, so importing
this module constructs no runtime — that happens in the lifespan on startup.
"""

from sentinel.api.app import create_app

app = create_app()


def main() -> None:
    import uvicorn

    from sentinel.config import get_settings

    settings = get_settings()
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level=settings.log_level.lower())  # noqa: S104


if __name__ == "__main__":
    main()
