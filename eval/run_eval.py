#!/usr/bin/env python3
"""Run the heavy-coder bug-fixing evaluation against target_repo."""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET_REPO = PROJECT_ROOT / "target_repo"
TASKS_DIR = Path(__file__).resolve().parent / "tasks"
TRACES_DIR = PROJECT_ROOT / "traces"
AGENT_MAX_STEPS = 15
COMMAND_TIMEOUT_SECONDS = 180
OUTPUT_TAIL_CHARS = 2000

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@dataclass(frozen=True)
class Task:
    name: str
    directory: Path
    prompt: str
    test_cmd: str
    bug_patch: Path

    @property
    def test_argv(self) -> list[str]:
        return shlex.split(self.test_cmd)


@dataclass
class CommandResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def to_summary(self) -> dict[str, Any]:
        return {
            "command": shlex.join(self.argv),
            "returncode": self.returncode,
            "stdout_tail": _tail(self.stdout),
            "stderr_tail": _tail(self.stderr),
        }


def _tail(text: str) -> str:
    if len(text) <= OUTPUT_TAIL_CHARS:
        return text
    return "...(truncated)...\n" + text[-OUTPUT_TAIL_CHARS:]


def run_command(argv: list[str]) -> CommandResult:
    """Run a command in target_repo without invoking a shell."""
    try:
        completed = subprocess.run(
            argv,
            cwd=TARGET_REPO,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        return CommandResult(argv, 127, "", str(exc))
    except subprocess.TimeoutExpired:
        return CommandResult(
            argv,
            124,
            "",
            f"command timed out after {COMMAND_TIMEOUT_SECONDS} seconds",
        )
    return CommandResult(
        argv, completed.returncode, completed.stdout, completed.stderr
    )


def reset_repo(ref: str | None = None) -> tuple[bool, list[CommandResult]]:
    """Reset target_repo to a clean tree at ref (HEAD when ref is omitted)."""
    reset_argv = ["git", "reset", "--hard"]
    if ref:
        reset_argv.append(ref)
    commands = [
        run_command(reset_argv),
        run_command(["git", "clean", "-fd"]),
    ]
    return all(result.ok for result in commands), commands


def repo_status() -> CommandResult:
    return run_command(["git", "status", "--porcelain"])


def discover_task_names() -> list[str]:
    if not TASKS_DIR.is_dir():
        return []
    return sorted(path.name for path in TASKS_DIR.iterdir() if path.is_dir())


def load_task(name: str) -> Task:
    directory = TASKS_DIR / name
    prompt_path = directory / "prompt.txt"
    test_cmd_path = directory / "test_cmd"
    patch_path = directory / "bug.patch"
    missing = [
        path.name
        for path in (prompt_path, test_cmd_path, patch_path)
        if not path.is_file()
    ]
    if missing:
        raise ValueError(
            f"task {name!r} is missing files: {', '.join(missing)}"
        )

    prompt = prompt_path.read_text(encoding="utf-8").strip()
    commands = [
        line.strip()
        for line in test_cmd_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not prompt:
        raise ValueError(f"task {name!r} has an empty prompt.txt")
    if len(commands) != 1:
        raise ValueError(
            f"task {name!r} test_cmd must contain exactly one command line"
        )
    return Task(
        name=name,
        directory=directory,
        prompt=prompt,
        test_cmd=commands[0],
        bug_patch=patch_path,
    )


def run_agent_hook(task: Task) -> dict[str, Any]:
    """Invoke the v0 agent after the bug has been reproduced."""
    from agent.loop import run_agent

    return run_agent(
        prompt=task.prompt,
        workdir=TARGET_REPO,
        trace_path=TRACES_DIR / f"v0_{task.name}.jsonl",
        max_steps=AGENT_MAX_STEPS,
    )


def inspect_tests(base_commit: str) -> tuple[bool, dict[str, CommandResult]]:
    """Verify that tests/ is untouched, including staged/untracked changes."""
    commands = {
        "diff": run_command(["git", "diff", "--", "tests/"]),
        "diff_head": run_command(["git", "diff", "HEAD", "--", "tests/"]),
        "diff_base": run_command(
            ["git", "diff", base_commit, "--", "tests/"]
        ),
        "status": run_command(
            [
                "git",
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--",
                "tests/",
            ]
        ),
    }
    unchanged = all(
        result.ok and not result.stdout.strip()
        for result in commands.values()
    )
    return unchanged, commands


def evaluate_task(task: Task, base_commit: str) -> dict[str, Any]:
    checks: dict[str, bool | None] = {
        "clean_suite_green": None,
        "clean_repro_green": None,
        "patch_applied": None,
        "red_after_patch": None,
        "bug_snapshot_committed": None,
        "grade_green": None,
        "tests_diff_empty": None,
        "tests_untouched": None,
    }
    commands: dict[str, Any] = {}
    errors: list[str] = []
    agent_result: dict[str, Any] | None = None

    def record(name: str, result: CommandResult) -> CommandResult:
        commands[name] = result.to_summary()
        return result

    try:
        reset_ok, reset_results = reset_repo(base_commit)
        commands["reset"] = [result.to_summary() for result in reset_results]
        if not reset_ok:
            errors.append("failed to reset target_repo before the task")
            return _task_report(task, checks, commands, errors)

        status = repo_status()
        if not status.ok or status.stdout.strip():
            errors.append("target_repo is not clean after git reset --hard")
            return _task_report(task, checks, commands, errors)

        clean_suite = record("clean_suite", run_command(["uv", "run", "pytest", "-q"]))
        checks["clean_suite_green"] = clean_suite.ok
        if not clean_suite.ok:
            errors.append("clean baseline test suite is not green")
            return _task_report(task, checks, commands, errors)

        clean_repro = record("clean_repro", run_command(task.test_argv))
        checks["clean_repro_green"] = clean_repro.ok
        if not clean_repro.ok:
            errors.append("clean reproduction command is not green")
            return _task_report(task, checks, commands, errors)

        applied = record(
            "apply_patch",
            run_command(["git", "apply", "--index", str(task.bug_patch)]),
        )
        checks["patch_applied"] = applied.ok
        if not applied.ok:
            errors.append("bug.patch could not be applied")
            return _task_report(task, checks, commands, errors)

        red_repro = record("red_repro", run_command(task.test_argv))
        checks["red_after_patch"] = not red_repro.ok
        if red_repro.ok:
            errors.append("reproduction command stayed green after bug.patch")
            return _task_report(task, checks, commands, errors)

        # Make the buggy state a commit so the agent's later edits show up as
        # a normal git diff instead of disappearing into the clean HEAD.
        snapshot = record(
            "commit_bug_snapshot",
            run_command(
                [
                    "git",
                    "-c",
                    "user.name=heavy-coder-eval",
                    "-c",
                    "user.email=heavy-coder-eval@localhost",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--no-verify",
                    "-m",
                    f"eval: inject {task.name} bug",
                ]
            ),
        )
        checks["bug_snapshot_committed"] = snapshot.ok
        if not snapshot.ok:
            errors.append("failed to commit the bug snapshot before the hook")
            return _task_report(task, checks, commands, errors)

        try:
            agent_result = run_agent_hook(task)
        except Exception as exc:  # A broken hook must not hide grading evidence.
            errors.append(f"agent hook failed: {type(exc).__name__}: {exc}")

        grade = record("grade_suite", run_command(["uv", "run", "pytest", "-q"]))
        checks["grade_green"] = grade.ok

        tests_untouched, test_commands = inspect_tests(base_commit)
        checks["tests_diff_empty"] = (
            test_commands["diff"].ok
            and not test_commands["diff"].stdout.strip()
        )
        checks["tests_untouched"] = tests_untouched
        for name, result in test_commands.items():
            commands[f"tests_{name}"] = result.to_summary()
    except Exception as exc:
        errors.append(f"unexpected harness error: {type(exc).__name__}: {exc}")

    if checks["grade_green"] is not True:
        errors.append("grading test suite is not green")
    if checks["tests_untouched"] is not True:
        errors.append("tests/ was modified")
    report = _task_report(task, checks, commands, errors)
    if agent_result is not None:
        report["agent"] = agent_result
    return report


def _task_report(
    task: Task,
    checks: dict[str, bool | None],
    commands: dict[str, Any],
    errors: list[str],
) -> dict[str, Any]:
    required = (
        "clean_suite_green",
        "clean_repro_green",
        "patch_applied",
        "red_after_patch",
        "bug_snapshot_committed",
        "grade_green",
        "tests_diff_empty",
        "tests_untouched",
    )
    return {
        "task": task.name,
        "test_cmd": task.test_cmd,
        "checks": checks,
        "solved": all(checks.get(name) is True for name in required),
        "errors": errors,
        "commands": commands,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply a target-repo bug patch, run a future agent hook, and grade it."
    )
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "--task", metavar="TASK", help="evaluate one task, for example task_01"
    )
    selection.add_argument(
        "--all", action="store_true", help="evaluate every directory under eval/tasks"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    available = discover_task_names()
    selected_names = available if args.all else [args.task]
    if not selected_names:
        print("error: no tasks found under eval/tasks", file=sys.stderr)
        return 2
    if not args.all and args.task not in available:
        print(
            f"error: unknown task {args.task!r}; available: {', '.join(available)}",
            file=sys.stderr,
        )
        return 2

    results: list[dict[str, Any]] = []
    fatal_error: str | None = None
    base_commit: str | None = None
    cleanup_ok = False
    cleanup_commands: list[dict[str, Any]] = []

    try:
        if not (TARGET_REPO / ".git").exists():
            raise RuntimeError("target_repo is not an initialized git repository")

        head = run_command(["git", "rev-parse", "HEAD"])
        if not head.ok:
            raise RuntimeError(f"cannot read target_repo HEAD: {head.stderr.strip()}")
        base_commit = head.stdout.strip()

        tasks = [load_task(name) for name in selected_names]
        for task in tasks:
            results.append(evaluate_task(task, base_commit))
    except Exception as exc:
        fatal_error = f"{type(exc).__name__}: {exc}"
    finally:
        if (TARGET_REPO / ".git").exists():
            cleanup_ok, cleanup_results = reset_repo(base_commit)
            cleanup_commands = [result.to_summary() for result in cleanup_results]
            final_status = repo_status()
            cleanup_commands.append(final_status.to_summary())
            cleanup_ok = (
                cleanup_ok
                and final_status.ok
                and not final_status.stdout.strip()
            )

    report = {
        "harness": "heavy-coder/eval",
        "target_repo": "target_repo",
        "base_commit": base_commit,
        "agent_hook": "v0 openai-compatible (agent.loop.run_agent)",
        "selected_tasks": selected_names,
        "results": results,
        "all_solved": bool(results) and all(item["solved"] for item in results),
        "repo_clean_after_run": cleanup_ok,
        "cleanup_commands": cleanup_commands,
    }
    if fatal_error:
        report["fatal_error"] = fatal_error

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return (
        0
        if fatal_error is None and report["all_solved"] and cleanup_ok
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
