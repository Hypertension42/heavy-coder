"""v0 naive tools for the heavy-coder agent."""

import subprocess
from pathlib import Path

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "读取 target_repo 下的文件内容",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "相对路径"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "在 target_repo 中按关键词搜索代码行",
            "parameters": {
                "type": "object",
                "properties": {"pattern": {"type": "string", "description": "搜索关键词"}},
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "覆盖写入 target_repo 下的文件（v0 故意用整文件覆盖，方便后续对比）",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_cmd",
            "description": "在 target_repo 目录下执行 shell 命令（如 pytest）",
            "parameters": {
                "type": "object",
                "properties": {"cmd": {"type": "string"}},
                "required": ["cmd"],
            },
        },
    },
]

_SEARCH_SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache"}


def _safe_path(workdir: Path, rel_path: str) -> Path:
    """最基础的目录约束，防止误操作跑出 target_repo"""
    full = (workdir / rel_path).resolve()
    if not full.is_relative_to(workdir.resolve()):
        raise ValueError(f"越界路径被拦截: {rel_path}")
    return full


def dispatch_tool(name: str, args: dict, workdir: Path) -> str:
    try:
        if name == "read_file":
            p = _safe_path(workdir, args["path"])
            return p.read_text(encoding="utf-8")

        if name == "search_text":
            pattern = args["pattern"]
            hits = []
            for p in workdir.rglob("*.py"):
                if _SEARCH_SKIP_DIRS.intersection(p.relative_to(workdir).parts):
                    continue
                for i, line in enumerate(
                    p.read_text(encoding="utf-8").splitlines(), 1
                ):
                    if pattern in line:
                        hits.append(f"{p.relative_to(workdir)}:{i}: {line}")
            return "\n".join(hits) if hits else "未找到匹配"

        if name == "write_file":
            p = _safe_path(workdir, args["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"], encoding="utf-8")
            return f"已写入 {args['path']}"

        if name == "run_cmd":
            proc = subprocess.run(
                args["cmd"],
                shell=True,
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=30,
            )
            return (
                f"exit_code={proc.returncode}\n"
                f"STDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}"
            )

        return f"未知工具: {name}"
    except Exception as e:
        return f"工具执行出错: {type(e).__name__}: {e}"
