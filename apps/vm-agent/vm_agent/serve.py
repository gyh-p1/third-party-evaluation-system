from __future__ import annotations

import os

import uvicorn

from vm_agent.app.config import load_settings


def main() -> None:
    config_path = os.environ.get("VM_AGENT_CONFIG") or "vm_agent/configs/agent.yaml"
    os.environ["VM_AGENT_CONFIG"] = config_path
    settings = load_settings(config_path)
    uvicorn.run("vm_agent.app.main:app", host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
