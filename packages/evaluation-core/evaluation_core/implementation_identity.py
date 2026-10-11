"""Fingerprint deployed product modules without reading configs, keys or jobs."""
from __future__ import annotations

import hashlib
from pathlib import Path


def implementation_identity(component: str, package_root: Path) -> dict:
    roots = {component: Path(package_root), "evaluationCore": Path(__file__).resolve().parent}
    components = {}
    try:
        for name, root in roots.items():
            digest = hashlib.sha256()
            files = sorted(root.rglob("*.py"), key=lambda path: path.relative_to(root).as_posix())
            files = [path for path in files if "tests" not in path.relative_to(root).parts]
            if not files:
                raise ValueError("implementation files are unavailable")
            for path in files:
                if path.is_symlink():
                    raise ValueError("implementation symlinks cannot establish identity")
                relative = path.relative_to(root).as_posix().encode("utf-8")
                content = path.read_bytes()
                digest.update(len(relative).to_bytes(4, "big"))
                digest.update(relative)
                digest.update(len(content).to_bytes(8, "big"))
                digest.update(content)
            components[name] = "sha256:" + digest.hexdigest()
    except (OSError, ValueError):
        return {"available": False, "components": {}}
    return {"available": True, "components": components}
