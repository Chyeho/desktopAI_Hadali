'''上下文工程：装配器 / 预算 / 工具标签

- builder : build_context / build_segments（三段装配）
- budget  : Token 估算、预算配额、按优先级裁剪
- labels  : [Tool: <name>] 标签注入与截断
'''
from backend.agent.context.budget import (
    DIALOG_RATIO,
    PROFILE_FIXED,
    TOOL_RESULT_MAX_TOKENS,
    TOTAL_TOKEN_BUDGET,
    Segment,
    estimate_tokens,
    trim_to_budget,
)
from backend.agent.context.builder import build_context, build_segments
from backend.agent.context.labels import SCOPE_HISTORY_LABEL, label_tool_result

__all__ = [
    "build_context",
    "build_segments",
    "trim_to_budget",
    "Segment",
    "estimate_tokens",
    "label_tool_result",
    "TOTAL_TOKEN_BUDGET",
    "DIALOG_RATIO",
    "PROFILE_FIXED",
    "TOOL_RESULT_MAX_TOKENS",
    "SCOPE_HISTORY_LABEL",
]
