# LLM-as-Judge 评分器（阶段二骨架）

本目录为评测体系**阶段二（质量度量）**落地评分器。

阶段二已登记：

- `persona_rubric.md`：人格一致性 / 人格漂移 5 分制评分 rubric
- `persona_judge.py`：rubric 加载与评分提示词拼装（真实评分留到阶段二收口）

阶段二仍待落地：

- 工具失败回复自然度评分（M4 从关键词粗筛升级为 LLM-as-Judge）
- 工具-陪伴切换自然度评分

约束（D8）：

- Judge 类用例统一加 `judge` marker，`evals/conftest.py` 默认跳过；
- 设置 `RUN_JUDGE_EVALS=1` 且具备 API Key 时才启用，不破坏「默认无 Key、无网络」基线；
- 评分结果只做参考，不进门控（门控在阶段三）；
- 不依赖外部平台（langsmith / deepeval / ragas），只用 pytest + 现有项目依赖；
- 新增用例放在 `evals/cases/`，测试入口放在 `evals/test_*.py`。
