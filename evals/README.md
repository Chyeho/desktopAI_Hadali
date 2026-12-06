# 行为评测（evals）

面向 LangGraph 情感陪伴主图的**行为回归**，与 `tests/` 的单元测试、`bench/` 的性能基准互补。

| 目录 | 定位 | 依赖 |
| --- | --- | --- |
| `tests/` | 模块/单元测试，覆盖纯逻辑与接口细节 | 无网络 |
| `evals/` | 给定输入 → 路由 / 工具 / 时间 / 容错 / 流式 / 记忆 | 默认无网络、无 API Key |
| `bench/` | 真实模型批量请求，统计延迟与工具率 | 需 API Key 与网络 |

## 运行

```powershell
# 全部确定性评测
uv run pytest evals/ -q

# 按指标类别
uv run pytest evals/test_routing.py -q
uv run pytest evals/test_time_injection.py -q
uv run pytest evals/test_tool_calls.py -q
uv run pytest evals/test_resilience.py -q
uv run pytest evals/test_stream_contract.py -q
uv run pytest evals/test_memory.py -q
uv run pytest evals/test_memory_reliability.py -q
uv run pytest evals/test_facts.py -q
uv run pytest evals/test_context_cases.py -q
uv run pytest evals/test_resume.py -q
uv run pytest evals/test_recall.py -q

# 单条用例
uv run pytest evals/ -q -k routing_game_confide_02
```

默认运行是**确定性回归**：不需要 API Key 与网络，`evals/live` 与 `judge` 用例会被跳过。
运行后生成 `evals/reports/latest.json`（已 gitignore）：包含 id、category、outcome、duration_ms、failure、retry_count，
以及汇总（总数、通过率 `pass_rate`、按类别统计、最慢 5 条 `slowest`、`total_retries`）。

### 实时冒烟（按需）

```powershell
# 需要 .env 中配置 API_KEY；未设置时自动 skip
$env:RUN_LIVE_EVALS = "1"
uv run pytest evals/live -m live -q
```

live 用例只断言结构（回复非空、无情绪标签/时间标记泄漏、emotion 合法），不断言具体措辞；
报告中以 `category=live` 区分。`bench/` 负责批量性能基准（延迟/工具率），live 只做最小连通性冒烟。

### LLM-as-Judge（默认跳过）

`judge` marker 的评分类用例默认跳过（`evals/conftest.py`），保证默认运行无 Key、无网络。
需要时：

```powershell
$env:RUN_JUDGE_EVALS = "1"
uv run pytest evals/ -m judge -q
```

评分结果仅作参考，不进门控（门控在阶段三）。

## 目录

```text
evals/
├── conftest.py            # 隔离 MCP、收集报告、默认跳过 judge
├── keywords.py            # 游戏拒绝词 / 失败解释词 / 禁用词 / 时间正则
├── cases/                 # 声明式用例（每个指标一个文件）
│   ├── routing_cases.py   # M2 路由
│   ├── time_cases.py      # M3 时间
│   ├── tool_cases.py      # M1 工具
│   ├── resilience_cases.py# M4 容错
│   ├── stream_cases.py    # M5 流式契约
│   ├── memory_cases.py    # M6 记忆
│   ├── memory_reliability_cases.py # M8 记忆可靠性（FAMA）
│   ├── fact_cases.py      # 事实提取 / 覆盖 / 噪声过滤
│   ├── context_cases.py   # 上下文标签 / 人格注入 / 技术不串味
│   ├── resume_cases.py    # M7 打断恢复（HITL 审批挂起 + 恢复）
│   ├── recall_cases.py    # L0 深度回查（固定召回注入）
│   └── tool_defs.py       # 本地假工具（不联网）
├── runners/graph_runner.py# 脚本化 LLM + 主图运行 + 统一断言 + 记忆/事实执行器
├── probes/                # 探针实现
│   ├── README.md
│   └── resume.py          # M7 打断恢复探针（interrupt → Command(resume)）
├── judges/                # 阶段二评分器骨架
│   ├── README.md
│   ├── persona_rubric.md  # 人格漂移 5 分制 rubric
│   ├── persona_judge.py   # rubric 加载 + 评分提示词拼装
│   ├── switching_rubric.md# 工具-陪伴切换自然度 5 分制 rubric
│   └── switching_judge.py # 切换自然度评分提示词拼装
├── reporting.py           # JSON 报告
├── test_routing.py        # M2 路由
├── test_time_injection.py # M3 时间注入
├── test_tool_calls.py     # M1 工具
├── test_resilience.py     # M4 容错
├── test_stream_contract.py# M5 流式契约
├── test_memory.py         # M6 记忆
├── test_memory_reliability.py # M8 记忆可靠性
├── test_facts.py          # 事实提取 / 覆盖
├── test_context_cases.py  # 上下文工程
├── test_resume.py         # M7 打断恢复
├── test_recall.py         # L0 深度回查
├── test_persona_judge.py  # 人格 / 切换 rubric 冒烟（judge，默认 skip）
├── live/
│   └── test_live_smoke.py # E3 实时冒烟（RUN_LIVE_EVALS=1）
└── reports/               # 运行产物（gitignore）
```

## 用例格式

```python
{
    "id": "routing_game_explicit_01",
    "category": "routing",              # routing / time / tool / resilience / stream / memory / memory_reliability / fact / context / resume / history_recall
    "description": "明确请求来一局五子棋 → game",
    "input": "陪我玩一局五子棋吧",
    "scripted_reply": "我还在学习下棋呢，暂时还不能陪你玩。",
    "streaming": False,                 # True 时走 stream_chat，验证增量
    "use_agent_tools": False,           # True 时注入真实工具列表（MCP 已被隔离）
    "expect": {
        "route": "game",
        "final_contains_any": ("还在学", "暂时"),
        "no_tool": ["get_current_time"],
    },
}
```

可用断言：`route` / `emotion` / `emotion_valid` / `human_prefix` / `ai_suffix` /
`tool_name` / `tool_message_count` / `tool_calls_le` / `no_tool_after_limit` /
`tool_content_contains` / `tool_status_error` /
`no_tool` / `tool_not_called` / `bound_tools_contain` / `bound_tools_exact` /
`bound_actual_contain` / `bound_actual_exact` /
`no_tool_messages` / `final_contains_any` / `forbid_in_final` / `deltas_clean` /
`deltas_join_equals_reply` / `deltas_no_emotion_tag` / `final_clean` / `no_tech_terms` /
`prompt_contains` / `prompt_forbid` / `tool_label_in_prompt`。

记忆 / 事实 / 上下文用例的额外断言：

- `run_memory_case`：`restored_contains_all` / `restored_no_tool_messages` / `restored_no_tool_calls` /
  `system_context_contains` / `system_context_forbid` / `facts_contain` / `facts_forbid`；
  用例字段 `first_turns` / `first_steps` / `second_steps`，或用 `seed_history` 直接构造历史文件。
- `run_fact_case`：`facts_contain` / `facts_forbid`（检查提炼结果而非原始日志）；用例字段 `turns` / `steps`。
- `run_case`（上下文）：`prompt_contains` / `prompt_forbid` / `tool_label_in_prompt` 断言最后一次送入模型的上下文。
- `run_recall_case`（L0 深度回查）：用例字段 `recall_hits`（固定召回结果，不依赖真实 embedding）；
  断言复用 `prompt_contains` / `prompt_forbid`，新增 `recall_in_prompt`（True 要求至少一个 `[Scope: history]`，False 要求不出现）。

约定：

- 用例只放数据，关键词引用 `evals/keywords.py`；
- 每个用例独立 `thread_id`，不写 `chat_history/`；
- 确定性用例的 LLM 由 `ScriptedLLM` 提供，工具通过参数注入，不访问网络；
- 不修改主图源码，不为评测加测试分支。

## 指标

- M2 路由：游戏意图进入 `game`，倾诉/模糊提到游戏仍为 `chat`（核心反例必测）。
- M3 时间：state 前缀/后缀、UI 增量与最终回复无时间标记、时间工具不在白名单且不被调用。
- M1 工具：注入本地假 `get_weather` / `web_search`，断言 ToolMessage 名称与结果片段，覆盖成功与空结果。
- M4 容错：工具抛异常/返回错误文本时图不中断、ToolMessage 标记 error、最终回复人格化且无技术字样；
  重试有界（`tool_calls_le` / `no_tool_after_limit`，首次 + ≤2 次重试）。
- M5 流式契约：增量拼接等于 `done.reply`，无情绪标签与时间标记，`emotion` 合法（非法回退 neutral）。
- M6 记忆：跨实例从 JSON 恢复历史，恢复时剥离 tool 中间消息（回归 role=tool 非法请求）。
- M8 记忆可靠性（FAMA）：两轮「声明偏好 A → 改口 B」后，最终前置画像采用 B，旧值不再注入；配套称呼记忆恢复。
- 事实（fact）：称呼 / 偏好 / 技术栈进入对应 namespace；偏好改口旧值不再是激活事实；工具堆栈/路径/报错原文不入库。
- 上下文（context）：工具结果注入上下文附 `[Tool: name]` 标签；人格底座前置注入；技术细节不串进情感回应。
- M7 打断恢复（`resume`）：工具调用间 `interrupt()` → `Command(resume=...)` 恢复；
  断言已完成的工具不重放（副作用计数为 1）、未配置敏感工具时不挂起、最终回复人格段仍在。
- L0 深度回查（`history_recall`）：固定召回结果注入后，上下文含 `[Scope: history]` 与关键片段，
  技术细节不串味；空召回时不注入任何片段（行为与无 L0 一致）。
- M1 工具补充：命中办公关键词时实际绑定工具追加 office 只读组，闲聊不追加（按需加载）。
- live：真实模型的闲聊 / 时间 / 工具三条冒烟，仅校验结构与过滤契约。
- judge：人格 / 切换自然度 rubric 冒烟，默认 skip（`RUN_JUDGE_EVALS=1` 启用），结果不进门控。

> 指标编号：项目内 `M5`=流式契约、`M6`=记忆恢复；桌面规格阶段二的 M5/M6 在项目落为
> **M7 `resume`（打断恢复，本目录 `test_resume.py`）** 与 **M8 `memory_reliability`（本目录）**。

## 新增一类指标

1. 在 `evals/cases/` 新建 `<指标>_cases.py`，用例只放数据（`id / category / description / input / scripted_steps / tools / expect`）；
2. 在 `evals/test_<指标>.py` 里用 `parametrize` 调 `run_case` + `assert_expect`；
3. 需要新断言时，在 `evals/runners/graph_runner.py` 的 `assert_expect` 增加字段，并通过 `_fail` 输出期望值；
4. 同步更新本 README 的断言清单与指标说明。

## 阶段三：工程纪律（datasets / experiments / 门控 / trace 回流）

阶段一完成了回归安全网，阶段二补齐质量度量与探针；阶段三把评测变成工程纪律，
**不改变 M1~M8 编号口径**，新增类别先在本 README 登记。

### 1. 可选 LangSmith（默认关闭）

仅在同时设置以下环境变量时才上报；默认运行与 `pytest evals/` **零网络**：

```powershell
$env:LANGCHAIN_TRACING_V2 = "true"
$env:LANGSMITH_API_KEY = "<your-key>"
$env:LANGSMITH_PROJECT = "hadali"   # 可选
```

- 本地 `logs/turns.jsonl` 始终是唯一真源；LangSmith 上报失败只告警，不影响对话或评测。
- 追踪点：`agent.llm` / `agent.tool_call` / `agent.reply` / `tools.execute` /
  `memory.facts` / `memory.vector_index` / `context.trim` / `game.notice`。
- 原生 LangChain tracing 在有 Key 时提供嵌套调用树；本项目追踪点作为补充。
- 评测运行默认不上报；如需评测专用配置，请在报告中记录环境变量，避免与线上 trace 混淆。

### 2. datasets / experiments

```powershell
# 导出稳定回归集（37 条确定性用例；写入 evals/reports/dataset_v1.jsonl，已 gitignore）
uv run python scripts/eval_dataset.py

# 可选上传 LangSmith（需要 Key；默认不联网）
uv run python scripts/eval_dataset.py --upload --dataset-name hadali-regression-v1

# 版本对比：先保存 baseline，再在改 prompt / 换模型 / 加工具后重跑
uv run pytest evals/ -q
copy evals\reports\latest.json evals\reports\baseline.json
# ... 修改后重跑 ...
uv run python scripts/eval_experiment.py --baseline evals/reports/baseline.json
```

- dataset 版本：`v1`，用例增删或语义变更时递增 `scripts/eval_dataset.py` 的 `DATASET_VERSION`。
- experiment 对照表输出到 `evals/reports/experiment_diff.md`（已 gitignore），结论抄入开发记录。

### 3. 评测门控

```powershell
uv run python scripts/run_eval_gate.py            # 跑 evals/ 并判定
uv run python scripts/run_eval_gate.py --skip-tests
```

- 硬条件：确定性用例全绿；软条件：`live` / `judge` 失败只告警。
- `retry_count` 超阈值（默认 0）会告警并列出用例，不靠调低 temperature 或删用例「变绿」。
- workflow 模板与接入说明：`docs/ci/`。

### 4. trace 采样回流闭环

1. 从 LangSmith 或本地 `logs/turns.jsonl` 挑选失败 / 低分 trace；
2. 人工确认问题是否可复现、是否属于行为缺陷（而非环境噪声）；
3. 转成 `evals/cases/<指标>_cases.py` 新用例（固定脚本、无网络），并在 `evals/test_*.py` 注册；
4. 更新本 README 指标说明与用例表，回归集版本递增；
5. 跑 `uv run pytest evals/ -q` 与门控，确认新用例先复现失败、修复后转绿。

### 5. 线上指标口径（先定义，不接真实线上）

| 指标 | 口径 | 采集点 |
| --- | --- | --- |
| 主动搭话打扰率 | 用户未回应 / 关闭主动关心的次数 ÷ 主动搭话次数 | 主动关心触发（可选，未实现） |
| 会话中断率 | 用户 Esc 打断或断开 SSE 的轮次 ÷ 总会话轮次 | `logs/turns.jsonl` + 客户端打断事件 |
| 工具失败可见率 | 结构化工具错误轮次 ÷ 含工具调用轮次 | `TurnTracer` `tool_calls` |
| 记忆回查命中率 | 召回非空轮次 ÷ 触发回查轮次 | `memory.vector_index` / L0 检索日志 |

> 主动关心触发（§6.7）本轮未实现，已作为遗留项记录；实现时需同步前后端契约与手工验收。

