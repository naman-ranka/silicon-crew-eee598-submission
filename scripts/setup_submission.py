#!/usr/bin/env python3
"""Setup helper for the EEE 598 Silicon Crew submission fork."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def command_text(command: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    import shlex

    return " ".join(shlex.quote(part) for part in command)


def run(command: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess[str]:
    print(f"$ {command_text(command)}")
    result = subprocess.run(command, cwd=cwd, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"Command failed with exit code {result.returncode}: {command_text(command)}")
    return result


def check_command(command: list[str], cwd: Path, label: str, required: bool) -> bool:
    executable = command[0]
    exe = shutil.which(executable) if not Path(executable).exists() else executable
    if not exe:
        status = "MISSING" if required else "optional missing"
        print(f"[{status}] {label}: {executable} not found in PATH")
        return False
    resolved_command = [exe, *command[1:]]
    try:
        result = subprocess.run(resolved_command, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except PermissionError as exc:
        status = "FAILED" if required else "optional failed"
        print(f"[{status}] {label}: {exc}")
        return False
    if result.returncode == 0:
        first_line = (result.stdout or "").strip().splitlines()
        suffix = f" - {first_line[0]}" if first_line else ""
        print(f"[OK] {label}{suffix}")
        return True
    status = "FAILED" if required else "optional failed"
    print(f"[{status}] {label}: exit code {result.returncode}")
    if result.stdout:
        print(result.stdout.strip())
    return False


def venv_python(root: Path) -> Path:
    if os.name == "nt":
        return root / ".venv" / "Scripts" / "python.exe"
    return root / ".venv" / "bin" / "python"


def create_venv(root: Path, python: str) -> Path:
    py = venv_python(root)
    if py.exists():
        print(f"[OK] Python venv exists: {py}")
        return py
    run([python, "-m", "venv", str(root / ".venv")], cwd=root)
    if not py.exists():
        raise RuntimeError(f"Virtual environment was created but Python was not found at {py}")
    return py


def ensure_env_template(root: Path) -> None:
    env_path = root / ".env"
    env_example = root / ".env.example"
    if env_path.exists():
        print("[OK] .env exists")
        return
    if not env_example.exists():
        print("[INFO] .env.example not found; skipping .env creation")
        return
    env_path.write_text(env_example.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    print("[OK] Created .env from .env.example. Codex automation uses Codex login; API keys are only needed for direct web/API LLM runs.")


def register_mcp(root: Path, codex_bin: str, mcp_name: str, python_path: Path) -> None:
    get_cmd = [codex_bin, "mcp", "get", mcp_name]
    server_script = root / "mcp_server.py"
    result = subprocess.run(get_cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    current = (result.stdout or "").lower()
    expected_python = str(python_path.resolve()).lower()
    expected_script = str(server_script.resolve()).lower()
    if result.returncode == 0 and expected_python in current and expected_script in current and "--codex-tools" in current:
        print(f"[OK] Codex MCP server already configured for this checkout: {mcp_name}")
        return
    if result.returncode == 0:
        print(f"[INFO] Refreshing stale Codex MCP server entry: {mcp_name}")
        run([codex_bin, "mcp", "remove", mcp_name], cwd=root)

    add_cmd = [
        codex_bin,
        "mcp",
        "add",
        mcp_name,
        "--",
        str(python_path),
        str(server_script),
        "--codex-tools",
    ]
    run(add_cmd, cwd=root)
    run(get_cmd, cwd=root)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare the Silicon Crew EEE 598 submission environment.")
    parser.add_argument("--python", default=sys.executable, help="Python executable used to create .venv.")
    parser.add_argument("--skip-install", action="store_true", help="Skip pip install -r requirements.txt.")
    parser.add_argument("--skip-venv", action="store_true", help="Use the current Python instead of creating .venv.")
    parser.add_argument("--no-register-mcp", action="store_true", help="Do not register the Codex MCP server.")
    parser.add_argument("--mcp-name", default="rtl-codex")
    parser.add_argument("--bootstrap-stdcells", action="store_true", help="Bootstrap stdcell models for post-synth sim.")
    parser.add_argument("--skip-tool-checks", action="store_true", help="Skip Codex/Icarus/Docker checks.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = repo_root()
    print(f"Repository root: {root}")

    if args.skip_venv:
        python_path = Path(sys.executable)
        print(f"[OK] Using current Python: {python_path}")
    else:
        python_path = create_venv(root, args.python)

    if not args.skip_install:
        run([str(python_path), "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel"], cwd=root)
        run([str(python_path), "-m", "pip", "install", "-r", "requirements.txt"], cwd=root)

    codex_bin = shutil.which("codex.cmd") or shutil.which("codex")
    ensure_env_template(root)
    if not args.skip_tool_checks:
        if codex_bin:
            check_command([codex_bin, "--version"], cwd=root, label="Codex CLI", required=True)
            check_command([codex_bin, "login", "status"], cwd=root, label="Codex login", required=True)
        else:
            print("[FAILED] Codex CLI: codex not found in PATH")
        check_command(["iverilog", "-V"], cwd=root, label="Icarus Verilog", required=True)
        check_command(["docker", "--version"], cwd=root, label="Docker CLI", required=False)
        check_command(["docker", "info"], cwd=root, label="Docker daemon", required=False)

    if not args.no_register_mcp:
        if not codex_bin:
            raise RuntimeError("Cannot register MCP server because Codex CLI is not in PATH.")
        register_mcp(root, codex_bin, args.mcp_name, python_path)

    if args.bootstrap_stdcells:
        run([str(python_path), "scripts/bootstrap_stdcells.py", "--workspace", "workspace", "--platform", "asap7"], cwd=root)
        run([str(python_path), "scripts/bootstrap_stdcells.py", "--workspace", "workspace", "--platform", "sky130hd"], cwd=root)

    print("\nSetup complete.")
    print("Run visible specs with:")
    print("  python codex-automate/run_submission.py --mode two-stage --spec-dir submission_specs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
