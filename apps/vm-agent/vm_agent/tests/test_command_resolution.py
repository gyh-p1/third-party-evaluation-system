from pathlib import Path

from vm_agent.app.command_resolution import resolve_workspace_executable


def _resolve(args: list[str], workspace: Path) -> list[str]:
    return resolve_workspace_executable(
        args,
        cwd=workspace,
        platform_name="Windows",
    )


def test_resolves_dot_backslash_executable_inside_workspace(tmp_path: Path) -> None:
    executable = tmp_path / "program.exe"
    executable.write_bytes(b"harmless-placeholder")

    original = [r".\program.exe", "--flag"]
    resolved = _resolve(original, tmp_path)

    assert resolved == [str(executable.resolve()), "--flag"]
    assert original == [r".\program.exe", "--flag"]


def test_resolves_nested_forward_slash_executable_inside_workspace(tmp_path: Path) -> None:
    executable = tmp_path / "source" / "program.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"harmless-placeholder")

    assert _resolve(["source/program.exe"], tmp_path) == [str(executable.resolve())]


def test_keeps_bare_path_command_even_when_same_named_file_exists(tmp_path: Path) -> None:
    (tmp_path / "python").write_bytes(b"not-an-interpreter")

    assert _resolve(["python", "main.py"], tmp_path) == ["python", "main.py"]


def test_keeps_absolute_executable_path(tmp_path: Path) -> None:
    executable = r"C:\tools\program.exe"

    assert _resolve([executable], tmp_path) == [executable]


def test_keeps_missing_explicit_relative_executable(tmp_path: Path) -> None:
    assert _resolve([r".\missing.exe"], tmp_path) == [r".\missing.exe"]


def test_keeps_path_that_resolves_outside_workspace(tmp_path: Path) -> None:
    outside_name = f"outside-{tmp_path.name}.exe"
    outside = tmp_path.parent / outside_name
    outside.write_bytes(b"harmless-placeholder")

    relative = rf"..\{outside_name}"
    assert _resolve([relative], tmp_path) == [relative]


def test_non_windows_platform_is_unchanged(tmp_path: Path) -> None:
    executable = tmp_path / "program"
    executable.write_bytes(b"harmless-placeholder")

    assert resolve_workspace_executable(
        ["./program"],
        cwd=tmp_path,
        platform_name="Linux",
    ) == ["./program"]


def test_agent_execution_modules_use_shared_resolver() -> None:
    project_root = Path(__file__).resolve().parents[2]
    main_source = (project_root / "vm_agent" / "app" / "main.py").read_text(
        encoding="utf-8"
    )
    collector_source = (
        project_root / "vm_agent" / "app" / "process_collector.py"
    ).read_text(encoding="utf-8")

    assert "resolve_workspace_executable(args, cwd=cwd)" in main_source
    assert "resolve_workspace_executable(args, cwd=cwd)" in collector_source
