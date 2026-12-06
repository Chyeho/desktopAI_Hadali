# 评测门控接入说明（阶段三）

项目当前没有 CI 平台。本目录只提供**可本地运行**的门控入口与 workflow 模板，
门控逻辑先可验证，再谈托管接入（执行文档 D4）。

## 一、本地门控

```powershell
uv run pytest -q                 # 单测
uv run python scripts/run_eval_gate.py
```

- 门控脚本会执行 `pytest evals/ -q`，再解析 `evals/reports/latest.json`。
- 退出码：`0` = 确定性用例全绿；`1` = 存在确定性失败或报告缺失。
- 只解析现有报告（不重跑）：

```powershell
uv run python scripts/run_eval_gate.py --skip-tests
```

## 二、判定规则（D5）

| 层级 | 规则 | 行为 |
| --- | --- | --- |
| 硬条件 | 确定性用例全部 passed | 任一失败 → 退出码 1，阻断合入 |
| 软条件 | `live` / `judge` 失败 | 只告警，不阻断 |
| 不稳定性 | `retry_count > --max-retry-warn`（默认 0） | 告警并列出用例，绝不掩盖 |

关键用例（M2 反例、M3 时间、M4 容错、M5 流式、M6 恢复、M7 打断恢复、M8 记忆可靠性、
`history_recall`）均为确定性用例，天然属于硬门控。

## 三、CI 平台接入

- 模板：[eval-gate.yml](./eval-gate.yml)（GitHub Actions 语法示例）。
- 需要 secrets / 环境变量：
  - 默认：无。评测无网络、无 API Key。
  - 可选 LangSmith：`LANGCHAIN_TRACING_V2=true`、`LANGSMITH_API_KEY`、`LANGSMITH_PROJECT`
    （只用于观测，不参与门控；未配置时零网络）。
- 平台无 `uv` 时，可先 `pip install uv` 或改用 `python -m pytest` / `python scripts/run_eval_gate.py`。

## 四、注意

- 不得通过调低 temperature、删除不稳定用例来让门控「变绿」；`retry_count` 用于暴露问题。
- `evals/reports/` 为运行产物，已 gitignore，只上传为 CI artifact。
