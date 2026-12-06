'''工具结果标签化与截断

对应架构 §4「工具结果标签化」与决策 D7：
- 工具返回内容强制附带 ``[Tool: <name>]`` 标签，帮助模型区分「陪伴语境」与「工具事实」；
- 注入前按 token 上限截断，避免技术细节串进情感回应。
'''
from __future__ import annotations

from backend.agent.context.budget import TOOL_RESULT_MAX_TOKENS, estimate_tokens

TOOL_LABEL_TEMPLATE = "[Tool: {name}]\n{content}"
# L0 深度回查标签：注入召回片段时由 retrieve.format_hits 使用（T1）
SCOPE_HISTORY_LABEL = "[Scope: history]"
TRUNCATION_MARK = "…（工具结果已截断）"


def _truncate(content: str, max_tokens: int) -> str:
    '''按 token 上限近似截断（token ≈ 字符数/2）'''
    if estimate_tokens(content) <= max_tokens:
        return content
    limit = max(1, max_tokens * 2)
    return content[:limit] + TRUNCATION_MARK


def label_tool_result(name: str, content: str,
                      max_tokens: int = TOOL_RESULT_MAX_TOKENS) -> str:
    '''给工具结果加标签并截断，返回可注入的文本'''
    body = _truncate(content or "", max_tokens)
    return TOOL_LABEL_TEMPLATE.format(name=name or "tool", content=body)
