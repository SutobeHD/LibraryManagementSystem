"""
PyInstaller entry-point for the RB_Backend sidecar.

The package modules (app/*.py) use relative imports — running app/main.py
directly fails with `attempted relative import with no known parent package`.
This wrapper loads `app.main` as a module so the relative imports resolve,
then hands off to uvicorn with the same host/port the dev workflow uses.
"""

import multiprocessing


def main():
    # Required on Windows when frozen — otherwise ProcessPoolExecutor children
    # try to re-spawn the bundle and tunnel themselves into a fork bomb.
    multiprocessing.freeze_support()

    # Before app.main: the desktop shell takes the token from the first stdout line.
    from app.auth import publish_session_token

    publish_session_token()

    import uvicorn

    from app.logging_utils import uvicorn_log_config
    from app.main import app

    # uvicorn's loggers do not propagate to the root logger: without the scrubbing
    # formatters its access lines and tracebacks carry absolute user paths.
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info", log_config=uvicorn_log_config())


if __name__ == "__main__":
    main()
