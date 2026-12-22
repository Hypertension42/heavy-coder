# heavy-coder

这是极简 Python Bug 修复评测的第一阶段：一个小型 Bug 靶场
（`target_repo/`）加一套自动化评测底座，并接入了 v0 Naive Agent
（OpenAI 兼容接口 + 5 个原子工具）。

## 克隆仓库

`target_repo/` 是一个独立的 git 仓库，在主仓库中以 submodule 形式挂载：

```bash
git clone --recurse-submodules https://github.com/Hypertension42/heavy-coder.git
```

如果已经克隆但 `target_repo/` 为空，执行：

```bash
git submodule update --init --recursive
```

## 目录结构

- `target_repo/` — 独立 git 仓库（submodule），包含纯 Python 的
  `stockroom` 库存/订单服务和 pytest 测试集。
- `eval/tasks/task_0{1,2,3}/` — 每个目录对应一个独立 Bug，包含
  `bug.patch`、`prompt.txt`，以及 `test_cmd` 中的单行复现命令。
- `eval/run_eval.py` — 负责重置靶场、应用 Bug、确认干净状态与变红状态、
  提交 Bug 快照、调用 Agent hook、判分，并校验 `tests/` 未被改动。
- `agent/tools.py` — v0 的 5 个工具、工具 schema 和分发器。
- `agent/loop.py` — 可复用的模型/工具循环和 JSONL trace 落盘。
- `agent/repl.py` — 多轮交互 REPL 入口。
- `agent/state.py`、`agent/guardrails.py` — 留给下一阶段的占位文件。
- `traces/` — 运行后生成的黑匣子 trace（已被 git 忽略）。

## 环境准备

```bash
uv sync
(cd target_repo && uv sync)
```

Agent 通过本机 Magpie gateway 调用模型。先确认 Magpie 已启动：

```bash
magpie serve
```

`magpie serve` 会占用当前终端，实际运行时请在另一个终端执行下面的命令。
首次使用先在项目根目录生成本地 `.env`（该文件已被 git 忽略）：

```bash
cp .env.example .env
```

默认配置指向本机 Magpie：

```bash
OPENAI_API_KEY=magpie-local
OPENAI_BASE_URL=http://127.0.0.1:3425/v1
MODEL_NAME=deepseek/deepseek-flash
```

本机 Magpie 在没有配置 gateway key 时不校验本地请求，所以这里用占位
key 即可。如果想换模型，修改 `MODEL_NAME` 为 `/v1/models` 里的任意模型；
如果不用 Magpie，也可以把这三项改成 DeepSeek、OpenRouter 或其他
OpenAI 兼容服务的地址、key 和模型名。`.env.example` 是同样的模板。

## 验证靶场

干净基线必须全部通过：

```bash
cd target_repo
uv run pytest -q
```

每个任务在对应补丁应用后都必须变红。请在 `target_repo/` 目录下执行：

```bash
for task in task_01 task_02 task_03; do
  git reset --hard >/dev/null && git clean -fd >/dev/null
  git apply "../eval/tasks/${task}/bug.patch"
  if bash -c "$(cat "../eval/tasks/${task}/test_cmd")"; then
    echo "错误：${task} 打上补丁后测试仍然通过"
    exit 1
  else
    echo "${task}：已按预期变红"
  fi
done
git reset --hard >/dev/null && git clean -fd >/dev/null
uv run pytest -q
```

## CI

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) 会在推送到 `main`、
提交 Pull Request 或手动触发时运行：

- 拉取私有 `target_repo` submodule（使用只读 deploy key，保存在仓库
  Secret `TARGET_DEPLOY_KEY` 中）
- 运行 `target_repo` 全套 pytest
- 编译检查 `agent/` 和 `eval/`
- 校验三个任务的补丁在干净基线下必绿、打上后必红，并在结束后恢复干净

CI 不运行 Agent 评测：Agent 需要可用的 LLM 额度（当前是本机 Magpie），
不适合放在公共 GitHub runner 上。CD 也暂未配置，因为项目目前还没有需要
部署的服务或产物。

## 运行 v0 Agent

回到项目根目录，先只跑 `task_01`：

```bash
cd ..
uv run --env-file .env python eval/run_eval.py --task task_01
```

评测底座会自动完成：重置靶场、确认干净状态、应用 Bug、确认测试变红、
把 Bug 状态提交为临时快照、调用 Agent、重新判分、检查 `tests/` 未被改动，
最后输出 JSON。临时快照让 Agent 修复后的改动能通过 `git diff` 看到，
评测结束后仍会重置回干净基线。
`solved` 和 `all_solved` 为 `true` 时进程退出码为 `0`。

运行全部任务：

```bash
uv run --env-file .env python eval/run_eval.py --all
```

每个任务的 trace 位于 `traces/v0_<task>.jsonl`，可以逐行查看模型调用了
哪些工具、拿到了什么结果、每一步消耗了多少 token。每次运行结束后，
`target_repo` 都会被重置回干净基线。

## 多轮 REPL

在项目根目录启动交互式的多轮对话：

```bash
uv run --env-file .env python -m agent.repl
```

默认工具工作目录是 `target_repo/`，可以用 `--workdir PATH` 指定其他目录。
每次用户输入都会沿用当前对话上下文，模型可以连续调用工具，最后输出答复：

```text
heavy-coder REPL | model=deepseek/deepseek-flash | workdir=.../target_repo
trace: .../traces/repl_20261222-173500.jsonl
输入 /help 查看命令，/exit 退出。

你> 读一下 src/stockroom/__init__.py，只回复前两行。
  [tool] read_file: src/stockroom/__init__.py

助手> """A tiny in-memory stockroom and order handling service."""
...
```

支持的命令：

- `/help`：查看帮助
- `/reset`：清空上下文，重新开始对话
- `/exit` / `/quit`：退出（也可以用 Ctrl-D）

每轮对话会写入 `traces/repl_<时间>.jsonl`，也可以用 `--trace FILE` 指定路径。
上下文会持续累积，长对话可以通过 `/reset` 清空。

## 问题记录

评测过程中暴露的踩坑和后续改进记录在
[GitHub Issues](https://github.com/Hypertension42/heavy-coder/issues)。
