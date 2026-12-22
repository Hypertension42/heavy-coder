"""A minimal multi-turn REPL for the heavy-coder agent."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.loop import create_client, run_turn

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKDIR = PROJECT_ROOT / "target_repo"
TRACES_DIR = PROJECT_ROOT / "traces"

CHAT_SYSTEM_PROMPT = """你是一个在命令行 REPL 中工作的编程助手。
你可以使用工具读取当前工作目录中的文件、搜索代码、精确编辑文件和运行命令。
约束：
- 修改已有文件优先使用 edit_file；write_file 只用于新建文件。
- 不要通过 run_cmd 直接改写源码文件。
- 没有实际执行过的操作不要声称已完成。
- 需要验证时先运行检查，再汇报结果。
- 除非用户明确要求，否则不要修改 tests/ 目录下的测试文件。
回答保持简洁。"""

HELP = """可用命令：
  /help   显示帮助
  /reset  清空对话上下文
  /exit   退出（也可以使用 /quit 或 Ctrl-D）

默认工具工作目录是 target_repo/，可用 --workdir 指定其他目录。"""


def _system_message(workdir: Path) -> dict[str, str]:
    return {
        "role": "system",
        "content": f"{CHAT_SYSTEM_PROMPT}\n当前工作目录：{workdir}",
    }


def _print_tool(name: str, args: dict[str, Any], result: str) -> None:
    if name == "run_cmd":
        detail = args.get("cmd", "")
    elif name == "search_text":
        detail = args.get("pattern", "")
    else:
        detail = args.get("path", "")
    detail = str(detail).replace("\n", " ")
    if len(detail) > 100:
        detail = detail[:97] + "..."
    print(f"  [tool] {name}: {detail}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="heavy-coder 多轮 REPL（OpenAI 兼容接口 + 工具调用）"
    )
    parser.add_argument(
        "--workdir",
        default=str(DEFAULT_WORKDIR),
        help="工具可访问的工作目录，默认 target_repo/",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=15,
        help="每轮用户输入最多进行多少步模型/工具调用",
    )
    parser.add_argument(
        "--trace",
        default=None,
        help="JSONL trace 路径，默认写入 traces/repl_<时间>.jsonl",
    )
    args = parser.parse_args(argv)

    workdir = Path(args.workdir).expanduser().resolve()
    if not workdir.is_dir():
        print(f"错误：工作目录不存在：{workdir}", file=sys.stderr)
        return 2
    if args.max_steps <= 0:
        print("错误：--max-steps 必须是正整数", file=sys.stderr)
        return 2

    if args.trace:
        trace_path = Path(args.trace).expanduser().resolve()
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        trace_path = TRACES_DIR / f"repl_{stamp}.jsonl"
    trace_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        client, model = create_client()
    except RuntimeError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    messages: list[dict[str, Any]] = [_system_message(workdir)]
    print(f"heavy-coder REPL | model={model} | workdir={workdir}")
    print(f"trace: {trace_path}")
    print("输入 /help 查看命令，/exit 退出。\n")

    turn = 0
    with trace_path.open("w", encoding="utf-8") as trace:
        while True:
            try:
                user_input = input("你> ").strip()
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print()
                continue

            if not user_input:
                continue

            if user_input.startswith("/"):
                if user_input in {"/exit", "/quit"}:
                    break
                if user_input == "/help":
                    print(HELP + "\n")
                    continue
                if user_input == "/reset":
                    messages = [_system_message(workdir)]
                    trace.write(
                        json.dumps({"event": "reset"}, ensure_ascii=False) + "\n"
                    )
                    trace.flush()
                    print("已清空对话上下文。\n")
                    continue
                print(f"未知命令：{user_input}。输入 /help 查看帮助。\n")
                continue

            turn += 1
            snapshot = len(messages)
            messages.append({"role": "user", "content": user_input})
            trace.write(
                json.dumps(
                    {"turn": turn, "event": "user", "content": user_input},
                    ensure_ascii=False,
                )
                + "\n"
            )
            trace.flush()

            try:
                result = run_turn(
                    client=client,
                    model=model,
                    messages=messages,
                    workdir=workdir,
                    trace_file=trace,
                    max_steps=args.max_steps,
                    on_tool=_print_tool,
                )
            except KeyboardInterrupt:
                del messages[snapshot:]
                print("\n已中断本轮对话。\n")
                continue
            except Exception as exc:
                del messages[snapshot:]
                print(f"\n请求失败：{type(exc).__name__}: {exc}\n")
                continue

            content = result.get("final_content")
            if content:
                print(f"\n助手> {content}\n")
            elif result.get("finished"):
                print("\n助手> （没有返回文本）\n")
            else:
                print(
                    f"\n本轮已达到 max_steps={args.max_steps}，未生成最终回复。\n"
                )

    print(f"\ntrace: {trace_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
