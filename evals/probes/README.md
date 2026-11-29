# 记忆与恢复探针

本目录放置评测体系**阶段二（质量度量）**的探针实现。

已落地：

- **M7 打断恢复探针**（`resume.py`）：工具调用间 `interrupt()` → `Command(resume=...)` 恢复，
  断言已完成的工具不重放、无重复副作用、未配置敏感工具时不挂起、最终回复人格段仍在。

配套：

- 用例数据：`evals/cases/resume_cases.py`；
- 执行入口：`evals/test_resume.py`；
- 断言字段：`category=resume`，报告沿用 stage 0 约定（`id / category / outcome / retry_count`）。

后续（阶段三或后续文档）：

- 跨会话人格一致性探针、M8 记忆可靠性扩展到更多偏好场景。

约束：

- 探针只测确定性的东西，不引入外部平台依赖；
- 用例数据放 `evals/cases/`，执行器放 `evals/runners/`，本目录只放探针实现；
- `category` 使用字符串（如 `resume` / `memory_reliability`），不要写死成枚举，保证报告字段可容纳新指标类型。

指标编号与评测体系三阶段路线的对照见 [`../README.md`](../README.md)。
