"""Entry point of the Python tool runner (app/python_runner/), a separate
deployment built from Dockerfile.runner: ``python runner_main.py``."""

import uvicorn

from app.python_runner.config import RunnerSettings

if __name__ == "__main__":
    cfg = RunnerSettings()
    uvicorn.run(
        "app.python_runner.app:create_app",
        factory=True,
        host=cfg.host,
        port=cfg.port,
        log_level=cfg.log_level.lower(),
    )
