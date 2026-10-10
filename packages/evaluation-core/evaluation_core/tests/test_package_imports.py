import subprocess
import sys
from pathlib import Path


def test_evaluation_contracts_import_does_not_require_inspect_ai():
    project_root = Path(__file__).resolve().parents[2]
    script = """
import builtins

original_import = builtins.__import__

def without_inspect_ai(name, *args, **kwargs):
    if name == "inspect_ai" or name.startswith("inspect_ai."):
        raise ModuleNotFoundError("inspect_ai intentionally unavailable")
    return original_import(name, *args, **kwargs)

builtins.__import__ = without_inspect_ai
from evaluation_core.evaluation_contracts import validate_evaluation_contract
assert callable(validate_evaluation_contract)
"""

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=project_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_vm_agent_runtime_contract_modules_are_importable():
    from evaluation_core.baseline_reference_builder import build_baseline_reference
    from evaluation_core.evaluation_contracts import validate_evaluation_contract
    from evaluation_core.evidence_builder import build_evidence_bundle
    from evaluation_core.input_profile_builder import compute_input_profile_hash

    assert callable(build_baseline_reference)
    assert callable(validate_evaluation_contract)
    assert callable(build_evidence_bundle)
    assert callable(compute_input_profile_hash)
