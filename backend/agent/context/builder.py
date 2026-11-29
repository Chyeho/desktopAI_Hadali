'''上下文装配器：缓存边界划分 + 预算裁剪 + 工具标签

固定三段（对应架构 §4 / 决策 D5）：
1. 前置：人格设定 + 全局用户画像（跨轮稳定，KV-Cache 友好，永不裁剪）；
2. 中段：关系状态摘要（首行标题永不裁剪）；
3. 后缀：最近对话 + 工具结果（带 ``[Tool: name]`` 标签，超预算先裁）。

``profile`` 为空且无关系摘要时，输出等价于旧行为 ``[SystemMessage(prompt), *messages]``。
'''
from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage

from backend.agent.context.budget import TOTAL_TOKEN_BUDGET, Segment, trim_to_budget
from backend.agent.context.labels import label_tool_result
from backend.agent.memory.profile import build_profile_text, build_relation_text


def _content(message: BaseMessage) -> str:
    return message.content if isinstance(message.content, str) else str(message.content)


def _front_text(system_prompt: str, profile: dict | None) -> str:
    '''前置段：人格 + 画像，空段不产生多余分隔'''
    parts: list[str] = []
    if system_prompt:
        parts.append(system_prompt)
    if profile:
        profile_text = build_profile_text(profile)
        if profile_text:
            parts.append(profile_text)
    return "\n\n".join(parts)


def build_segments(state: dict, system_prompt: str = "",
                   profile: dict | None = None) -> list[Segment]:
    '''把 state 拆分为有序装配段（供 budget 裁剪与测试检查）'''
    segments: list[Segment] = []

    front = _front_text(system_prompt, profile)
    if front:
        segments.append(Segment("system", front, "persona", pinned=True))

    relation = build_relation_text(profile) if profile else ""
    if relation:
        segments.append(Segment("system", relation, "relation"))

    for message in state.get("messages") or []:
        if isinstance(message, ToolMessage):
            segment = Segment(
                "tool",
                label_tool_result(getattr(message, "name", "") or "tool", _content(message)),
                "tool",
                message=message,
            )
            segments.append(segment)
        else:
            role = "human" if isinstance(message, HumanMessage) else (
                "ai" if getattr(message, "type", "") == "ai" else "system"
            )
            segments.append(Segment(role, _content(message), "dialog", message=message))
    return segments


def _to_messages(segments: list[Segment]) -> list[BaseMessage]:
    '''把裁剪后的装配段还原为消息列表（工具段重建以注入标签/截断）'''
    messages: list[BaseMessage] = []
    for segment in segments:
        if segment.kind in ("persona", "relation"):
            messages.append(SystemMessage(content=segment.content))
        elif isinstance(segment.message, ToolMessage):
            messages.append(ToolMessage(
                content=segment.content,
                tool_call_id=segment.message.tool_call_id,
                name=getattr(segment.message, "name", None),
            ))
        elif segment.message is not None:
            messages.append(segment.message)
        else:
            messages.append(SystemMessage(content=segment.content))
    return messages


def build_context(state: dict, system_prompt: str = "", profile: dict | None = None,
                  budget: int = TOTAL_TOKEN_BUDGET) -> list[BaseMessage]:
    '''装配本轮送入模型的上下文（人格 + 画像前置 / 关系摘要中段 / 对话+工具后缀）'''
    segments = build_segments(state, system_prompt, profile)
    kept, _ = trim_to_budget(segments, budget)
    return _to_messages(kept)
