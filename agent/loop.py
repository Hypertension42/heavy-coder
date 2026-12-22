"""v0 naive agent loop with tools and a JSONL trace."""

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from openai import OpenAI

from agent.tools import TOOL_SCHEMAS, dispatch_tool

SYSTEM_PROMPT = """你是一个负责修复 Python 代码 Bug 的工程师。
你可以使用提供的工具读取代码、搜索关键词、修改文件、运行 pytest 验证。
约束：
- 不要修改 tests/ 目录下的测试文件。
- 修改已有文件优先使用 edit_file；write_file 只用于新建文件。
- 不要通过 run_cmd 直接改写源码文件。
- 修复完成后确认 pytest 通过再结束。"""


ToolCallback = Callable[[str, dict[str, Any], str], None]


def create_client() -> tuple[OpenAI, str]:
    """Build the OpenAI-compatible client and resolve the model name."""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "缺少环境变量 OPENAI_API_KEY，无法调用 OpenAI 兼容接口。"
            "请使用 uv run --env-file .env 运行。"
        )

    # 兼容 Magpie / DeepSeek / OpenRouter / OpenAI
    client = OpenAI(
        api_key=api_key,
        base_url=os.environ.get("OPENAI_BASE_URL", "https://api.deepseek.com"),
    )
    model = os.environ.get("MODEL_NAME", "deepseek-chat")
    return client, model


def run_turn(
    client: OpenAI,
    model: str,
    messages: list[dict[str, Any]],
    workdir: Path,
    trace_file: TextIO,
    max_steps: int = 15,
    on_tool: ToolCallback | None = None,
) -> dict[str, Any]:
    """Run one model turn until it answers, executing any tool calls.

    ``messages`` is mutated in place, which lets the REPL keep context across
    multiple user turns.
    """
    total_tokens = 0
    steps_taken = 0
    finished = False
    final_content: str | None = None

    for step in range(1, max_steps + 1):
        steps_taken = step
        t0 = time.time()

        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOL_SCHEMAS,
            temperature=0.0,
        )

        msg = resp.choices[0].message
        usage = (resp.usage.total_tokens or 0) if resp.usage else 0
        total_tokens += usage

        # 1. 把模型这一轮的回复（含 tool_calls）追加进上下文
        messages.append(msg.model_dump(exclude_none=True))

        # 如果模型不调工具了，说明它认为自己做完了
        if not msg.tool_calls:
            final_content = msg.content
            finished = True
            trace_file.write(
                json.dumps(
                    {
                        "step": step,
                        "event": "finish",
                        "content": msg.content,
                        "tokens": usage,
                        "latency_s": round(time.time() - t0, 2),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            trace_file.flush()
            break

        # 2. 逐个执行工具，并把结果以 role="tool" 塞回上下文
        for tc in msg.tool_calls:
            fn_name = tc.function.name
            try:
                fn_args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                fn_args = {}
                result = "参数不是合法 JSON，请重试"
            else:
                if not isinstance(fn_args, dict):
                    fn_args = {}
                    result = "参数必须是 JSON 对象，请重试"
                else:
                    result = dispatch_tool(fn_name, fn_args, workdir)

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": result,
                }
            )

            # 3. 黑匣子落盘，方便事后复盘坏例
            trace_file.write(
                json.dumps(
                    {
                        "step": step,
                        "tool": fn_name,
                        "args": fn_args,
                        "result_preview": result[:400],
                        "tokens": usage,
                        "latency_s": round(time.time() - t0, 2),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            trace_file.flush()

            if on_tool is not None:
                on_tool(fn_name, fn_args, result)

    return {
        "steps": steps_taken,
        "total_tokens": total_tokens,
        "finished": finished,
        "final_content": final_content,
    }


def run_agent(
    prompt: str,
    workdir: str | Path,
    trace_path: str | Path,
    max_steps: int = 15,
) -> dict:
    workdir = Path(workdir).resolve()
    trace_path = Path(trace_path)
    trace_path.parent.mkdir(parents=True, exist_ok=True)

    client, model = create_client()

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]

    with trace_path.open("w", encoding="utf-8") as f:
        result = run_turn(
            client=client,
            model=model,
            messages=messages,
            workdir=workdir,
            trace_file=f,
            max_steps=max_steps,
        )

    return {
        "model": model,
        "steps": result["steps"],
        "total_tokens": result["total_tokens"],
        "trace_path": str(trace_path),
    }
