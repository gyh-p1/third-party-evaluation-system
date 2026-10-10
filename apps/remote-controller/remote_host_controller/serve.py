from __future__ import annotations

import os

import uvicorn

from remote_host_controller.app.core.config import load_settings


def main() -> None:
    config_path = os.environ.get("REMOTE_HOST_CONTROLLER_CONFIG") or "remote_host_controller/configs/controller.yaml"
    os.environ["REMOTE_HOST_CONTROLLER_CONFIG"] = config_path
    settings = load_settings(config_path)
    uvicorn.run("remote_host_controller.app.main:app", host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
