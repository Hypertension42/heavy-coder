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
            "name": "edit_file",
            "description": "精确修改 target_repo 下已有的文件：用 new_string 替换 old_string。修改已有文件优先使用本工具，避免整文件覆盖。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {
                        "type": "string",
                        "description": "必须与文件当前内容完全一致，默认要求只出现一次",
                    },
                    "new_string": {"type": "string"},
                    "replace_all": {
                        "type": "boolean",
                        "description": "可选；为 true 时替换所有匹配",
                    },
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "在 target_repo 下创建新文件。仅用于目标文件不存在的场景；修改已有文件请用 edit_file。",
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
            "description": "在 target_repo 目录下执行 shell 命令（主要用于运行 pytest 等验证命令）",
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

        if name == "edit_file":
            p = _safe_path(workdir, args["path"])
            old_string = args["old_string"]
            new_string = args["new_string"]
            replace_all = bool(args.get("replace_all", False))
            if not old_string:
                return "编辑失败: old_string 不能为空"
            if not p.is_file():
                return f"编辑失败: 文件不存在: {args['path']}"

            text = p.read_text(encoding="utf-8")
            matches = text.count(old_string)
            if matches == 0:
                return "编辑失败: 未找到 old_string，请先 read_file 确认当前内容后再重试"
            if matches > 1 and not replace_all:
                return (
                    f"编辑失败: old_string 出现了 {matches} 次，请提供更多上下文，"
                    "或设置 replace_all=true"
                )

            updated = (
                text.replace(old_string, new_string)
                if replace_all
                else text.replace(old_string, new_string, 1)
            )
            if updated == text:
                return f"未修改 {args['path']}: old_string 与 new_string 相同"
            p.write_text(updated, encoding="utf-8")
            replaced = matches if replace_all else 1
            return f"已修改 {args['path']}: 替换 {replaced} 处"

        if name == "write_file":
            p = _safe_path(workdir, args["path"])
            if p.exists():
                return (
                    f"写入失败: 文件已存在: {args['path']}。"
                    "修改已有文件请用 edit_file；write_file 只用于创建新文件"
                )
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"], encoding="utf-8")
            return f"已创建 {args['path']}"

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
