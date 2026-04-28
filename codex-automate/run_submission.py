#!/usr/bin/env python3
"""Single-entry Codex automation runner for the EEE 598 submission.

This script intentionally drives Codex CLI + the Silicon Crew MCP server. It
does not call any LLM provider API directly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class StepResult:
    name: str
    command: list[str]
    prompt_path: Path
    events_path: Path
    last_message_path: Path
    stderr_path: Path
    returncode: int | None
    timed_out: bool

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def short_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def safe_slug(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", text.strip())
    slug = slug.strip("._-").lower()
    return slug or "spec"


def display_command(command: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    import shlex

    return " ".join(shlex.quote(part) for part in command)


def default_python_path(root: Path) -> Path:
    if os.name == "nt":
        candidate = root / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = root / ".venv" / "bin" / "python"
    return candidate if candidate.exists() else Path(sys.executable)


def find_codex() -> str:
    codex = shutil.which("codex.cmd") or shutil.which("codex")
    if not codex:
        raise RuntimeError("Codex CLI was not found in PATH. Install/login to Codex first.")
    return codex


def discover_specs(spec_dir: Path) -> list[Path]:
    if spec_dir.is_file():
        specs = [spec_dir]
    else:
        specs = sorted(p for p in spec_dir.rglob("*.yaml") if p.is_file())
    if not specs:
        raise RuntimeError(f"No YAML specs found under {spec_dir}")
    return specs


def relative_or_absolute(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def ensure_mcp_server(
    codex_bin: str,
    server_name: str,
    python_path: Path,
    server_script: Path,
    ensure: bool,
) -> None:
    get_cmd = [codex_bin, "mcp", "get", server_name]
    got = subprocess.run(get_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    expected_python = str(python_path.resolve()).lower()
    expected_script = str(server_script.resolve()).lower()
    current = (got.stdout or "").lower()
    if got.returncode == 0 and expected_python in current and expected_script in current and "--codex-tools" in current:
        return
    if got.returncode == 0:
        if not ensure:
            raise RuntimeError(
                f"MCP server '{server_name}' exists but does not point to this submission checkout. "
                "Run with --ensure-mcp to refresh it."
            )
        remove_cmd = [codex_bin, "mcp", "remove", server_name]
        print(f"Refreshing Codex MCP server '{server_name}': {display_command(remove_cmd)}")
        removed = subprocess.run(remove_cmd, text=True)
        if removed.returncode != 0:
            raise RuntimeError(f"Failed to remove stale MCP server '{server_name}'")
    if not ensure:
        raise RuntimeError(
            f"MCP server '{server_name}' is not configured. "
            "Run with --ensure-mcp or add it with 'codex mcp add'."
        )
    if not python_path.exists():
        raise RuntimeError(f"Python path for MCP server does not exist: {python_path}")
    if not server_script.exists():
        raise RuntimeError(f"MCP server script does not exist: {server_script}")

    add_cmd = [
        codex_bin,
        "mcp",
        "add",
        server_name,
        "--",
        str(python_path),
        str(server_script),
        "--codex-tools",
    ]
    print(f"Adding Codex MCP server '{server_name}': {display_command(add_cmd)}")
    added = subprocess.run(add_cmd, text=True)
    if added.returncode != 0:
        raise RuntimeError(f"Failed to add MCP server '{server_name}'")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def terminate_process_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    else:
        process.kill()


def run_codex_step(
    *,
    codex_bin: str,
    root: Path,
    model: str,
    prompt: str,
    prompt_path: Path,
    events_path: Path,
    last_message_path: Path,
    stderr_path: Path,
    resume: bool,
    timeout_seconds: int,
    dry_run: bool,
) -> StepResult:
    if resume:
        command = [
            codex_bin,
            "exec",
            "resume",
            "--last",
            "--model",
            model,
            "--full-auto",
            "--json",
            "--output-last-message",
            str(last_message_path),
            "-",
        ]
    else:
        command = [
            codex_bin,
            "exec",
            "--model",
            model,
            "--full-auto",
            "--json",
            "--output-last-message",
            str(last_message_path),
            "-",
        ]

    if dry_run:
        print(f"DRY RUN: {display_command(command)}")
        return StepResult(
            name=prompt_path.stem,
            command=command,
            prompt_path=prompt_path,
            events_path=events_path,
            last_message_path=last_message_path,
            stderr_path=stderr_path,
            returncode=0,
            timed_out=False,
        )

    write_text(prompt_path, prompt)
    events_path.parent.mkdir(parents=True, exist_ok=True)
    last_message_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)

    timed_out = False
    returncode: int | None
    with events_path.open("w", encoding="utf-8", newline="\n") as events, stderr_path.open(
        "w", encoding="utf-8", newline="\n"
    ) as stderr:
        process = subprocess.Popen(
            command,
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=events,
            stderr=stderr,
            text=True,
            encoding="utf-8",
        )
        try:
            process.communicate(prompt, timeout=max(1, timeout_seconds))
        except subprocess.TimeoutExpired:
            timed_out = True
            terminate_process_tree(process)
            process.communicate()
        returncode = process.returncode

    return StepResult(
        name=prompt_path.stem,
        command=command,
        prompt_path=prompt_path,
        events_path=events_path,
        last_message_path=last_message_path,
        stderr_path=stderr_path,
        returncode=returncode,
        timed_out=timed_out,
    )


def load_pareto_prompt(root: Path, prompt_file: Path) -> str:
    path = prompt_file if prompt_file.is_absolute() else root / prompt_file
    if path.exists():
        return path.read_text(encoding="utf-8")
    return (
        "Run a bounded Pareto sweep for the verified design. Explore timing, area, "
        "and power by varying clock period, utilization, and one reasonable "
        "architecture variant. Keep only fully verified points as candidates."
    )


def bootstrap_prompt(mcp_server: str, session_name: str, model: str) -> str:
    return f"""Use MCP server "{mcp_server}".
SESSION_NAME: "{session_name}"
1) call create_session_tool with session_name "{session_name}" and model_name "{model}"
2) call inject_architect_prompt with session_id "{session_name}"
3) do not implement any design yet
4) output exactly: READY
"""


def two_stage_design_prompt(mcp_server: str, session_name: str, spec_path: str) -> str:
    return f"""Continue from previous context.
Use MCP server "{mcp_server}".
SESSION_NAME: "{session_name}"
Activate and use session "{session_name}" for all tool calls.

This is the main two-stage EEE 598 submission flow.

Stage 1: use load_yaml_spec_file with yaml_path="{spec_path}" and produce a fully verified Spec2GDS result.
Required baseline flow: implement RTL, write a self-checking testbench, run linter_tool,
run RTL simulation_tool, run start_synthesis + wait_for_synthesis, collect
get_synthesis_metrics, run post_synth simulation_tool, and generate_report_tool.

Stage 2: after the baseline is verified, run 4-5 bounded Pareto/DSE iterations across
timing, area, and power. Use industry-level utilization choices where practical. If a
stronger point is not fully verified, keep the best fully verified point.

Finalize with the generated file names, report path, run ids, and the best verified
operating point.
"""


def three_stage_design_prompt(mcp_server: str, session_name: str, spec_path: str) -> str:
    return f"""Continue from previous context.
Use MCP server "{mcp_server}".
SESSION_NAME: "{session_name}"
Activate and use session "{session_name}" for all tool calls.

Run only the baseline Spec2GDS flow for yaml_path="{spec_path}".
Required flow: load_yaml_spec_file, implement RTL, write a self-checking testbench,
linter_tool, RTL simulation_tool, start_synthesis + wait_for_synthesis,
get_synthesis_metrics, post_synth simulation_tool, and generate_report_tool.
Achieve a verified baseline before concluding this stage. Do not run the Pareto sweep yet.
"""


def three_stage_pareto_prompt(mcp_server: str, session_name: str, pareto_prompt_text: str) -> str:
    return f"""Continue from previous context.
Use MCP server "{mcp_server}".
SESSION_NAME: "{session_name}"
Activate and use session "{session_name}" for all tool calls.

The baseline design from the previous stage is already verified. Do not redo the
baseline flow. Begin the Pareto/DSE sweep immediately using these instructions:

<pareto_sweep_instructions>
{pareto_prompt_text}
</pareto_sweep_instructions>
"""


def append_manifest(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run EEE 598 Silicon Crew submission specs through Codex + MCP.")
    parser.add_argument("--mode", choices=["two-stage", "three-stage"], default="two-stage")
    parser.add_argument("--spec-dir", default="submission_specs", help="YAML file or directory containing YAML specs.")
    parser.add_argument("--model", default="gpt-5.3-codex")
    parser.add_argument("--mcp-server", default="rtl-codex")
    parser.add_argument("--session-prefix", default="eee598")
    parser.add_argument("--output-dir", default="codex-automate/runs/submission")
    parser.add_argument("--pareto-prompt-file", default="prompts/architect/pareto_sweep_prompt_v1.md")
    parser.add_argument("--bootstrap-timeout", type=int, default=180)
    parser.add_argument("--design-timeout", type=int, default=900)
    parser.add_argument("--pareto-timeout", type=int, default=1200)
    parser.add_argument("--limit", type=int, default=0, help="Optional limit for smoke/debug runs.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned commands without invoking Codex.")
    parser.add_argument("--ensure-mcp", dest="ensure_mcp", action="store_true", default=True)
    parser.add_argument("--no-ensure-mcp", dest="ensure_mcp", action="store_false")
    parser.add_argument("--mcp-python", default="", help="Python executable used to launch mcp_server.py.")
    parser.add_argument("--mcp-server-script", default="mcp_server.py")
    parser.add_argument("--stop-on-failure", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = repo_root()
    spec_root = Path(args.spec_dir)
    if not spec_root.is_absolute():
        spec_root = root / spec_root

    specs = discover_specs(spec_root)
    if args.limit > 0:
        specs = specs[: args.limit]

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_root = Path(args.output_dir)
    if not output_root.is_absolute():
        output_root = root / output_root
    run_dir = output_root / timestamp
    manifest_path = run_dir / "run_manifest.jsonl"

    codex_bin = "codex"
    if not args.dry_run:
        codex_bin = find_codex()
        mcp_python = Path(args.mcp_python) if args.mcp_python else default_python_path(root)
        if not mcp_python.is_absolute():
            mcp_python = root / mcp_python
        mcp_script = Path(args.mcp_server_script)
        if not mcp_script.is_absolute():
            mcp_script = root / mcp_script
        ensure_mcp_server(codex_bin, args.mcp_server, mcp_python, mcp_script, args.ensure_mcp)

    print(f"Repo root : {root}")
    print(f"Mode      : {args.mode}")
    print(f"Model     : {args.model}")
    print(f"MCP       : {args.mcp_server}")
    print(f"Specs     : {len(specs)}")
    print(f"Run dir   : {run_dir}")

    pareto_text = load_pareto_prompt(root, Path(args.pareto_prompt_file))
    failures = 0

    for index, spec in enumerate(specs, start=1):
        spec_text_path = relative_or_absolute(spec, root)
        label = safe_slug(spec.stem)
        prompt_hash = short_hash(spec_text_path)
        session_name = f"{safe_slug(args.session_prefix)}_{timestamp}_{index:03d}_{label}_{prompt_hash}"
        prefix = f"{index:03d}_{label}"

        print(f"\n[{index}/{len(specs)}] {spec_text_path}")
        print(f"Session: {session_name}")

        record = {
            "idx": index,
            "mode": args.mode,
            "spec": spec_text_path,
            "session_name": session_name,
            "workspace": f"workspace/{session_name}",
            "timestamp": datetime.now().isoformat(),
        }

        steps: list[tuple[str, str, bool, int]] = [
            (
                "bootstrap",
                bootstrap_prompt(args.mcp_server, session_name, args.model),
                False,
                args.bootstrap_timeout,
            )
        ]
        if args.mode == "two-stage":
            steps.append(
                (
                    "two_stage_design_and_pareto",
                    two_stage_design_prompt(args.mcp_server, session_name, spec_text_path),
                    True,
                    args.design_timeout,
                )
            )
        else:
            steps.extend(
                [
                    (
                        "three_stage_baseline",
                        three_stage_design_prompt(args.mcp_server, session_name, spec_text_path),
                        True,
                        args.design_timeout,
                    ),
                    (
                        "three_stage_pareto",
                        three_stage_pareto_prompt(args.mcp_server, session_name, pareto_text),
                        True,
                        args.pareto_timeout,
                    ),
                ]
            )

        step_records = []
        for step_name, prompt, resume, timeout in steps:
            prompt_path = run_dir / f"{prefix}_{step_name}_prompt.txt"
            events_path = run_dir / f"{prefix}_{step_name}_events.jsonl"
            last_path = run_dir / f"{prefix}_{step_name}_last.txt"
            stderr_path = run_dir / f"{prefix}_{step_name}_stderr.log"
            print(f"  - {step_name} (timeout {timeout}s)")
            result = run_codex_step(
                codex_bin=codex_bin,
                root=root,
                model=args.model,
                prompt=prompt,
                prompt_path=prompt_path,
                events_path=events_path,
                last_message_path=last_path,
                stderr_path=stderr_path,
                resume=resume,
                timeout_seconds=timeout,
                dry_run=args.dry_run,
            )
            step_records.append(
                {
                    "name": step_name,
                    "ok": result.ok,
                    "returncode": result.returncode,
                    "timed_out": result.timed_out,
                    "prompt": relative_or_absolute(result.prompt_path, root),
                    "events": relative_or_absolute(result.events_path, root),
                    "last_message": relative_or_absolute(result.last_message_path, root),
                    "stderr": relative_or_absolute(result.stderr_path, root),
                    "command": result.command,
                }
            )
            if not result.ok:
                failures += 1
                print(f"    FAILED: returncode={result.returncode}, timed_out={result.timed_out}")
                if args.stop_on_failure:
                    break
                break
            print("    ok")

        record["steps"] = step_records
        record["ok"] = bool(step_records) and all(step["ok"] for step in step_records)
        if not args.dry_run:
            append_manifest(manifest_path, record)
        elif step_records:
            print("  dry-run manifest record:")
            print(json.dumps(record, indent=2))

        if args.stop_on_failure and failures:
            break

    print("\nSubmission run complete.")
    print(f"Run dir: {run_dir}")
    if failures:
        print(f"Failures: {failures}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
