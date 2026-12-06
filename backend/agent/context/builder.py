'''上下文装配器：缓存边界划分 + 预算裁剪 + 工具标签

固定四段（对应架构 §4 / 决策 D5、D2）：
1. 前置：人格设定 + 全局用户画像（跨轮稳定，KV-Cache 友好，永不裁剪）；
2. 中段：关系状态摘要（首行标题永不裁剪）；
3. 动态：L0 召回片段（``[Scope: history]``，作为后缀动态段，超预算先裁）；
4. 后缀：最近对话 + 工具结果（带 ``[Tool: name]`` 标签，超预算先裁）。

``profile`` 为空、无关系摘要且无召回时，输出等价于旧行为
``[SystemMessage(prompt), *messages]``。
'''
from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage

from backend.agent.context.budget import TOTAL_TOKEN_BUDGET, Segment, trim_to_budget
from backend.agent.context.labels import label_tool_result
from backend.agent.memory.profile import build_profile_text, build_relation_text
from backend.core.tracing import report_span_now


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


def build_env_text(state: dict) -> str:
    '''环境状态约束（只注入提示词，不新增 SSE 事件、不写镜像，D14）

    - TTS down：声音故障，只能用文字，请以人格化语气说明；
    - MCP loading：相关工具正在后台加载，可先安抚并稍后重试。
    '''
    parts: list[str] = []
    if state.get("tts_status") == "down":
        parts.append(
            "【环境】当前语音发声不可用（声音故障），只能以文字回复；"
            "请用符合人格的温柔语气向用户说明，不要提技术细节。"
        )
    mcp_status = state.get("mcp_status") or {}
    loading = [name for name, status in mcp_status.items() if status == "loading"]
    if loading:
        parts.append(
            f"【环境】工具服务 {('、'.join(loading))} 正在后台加载；"
            "可先安抚用户并请其稍等，稍后重试同一个工具即可。"
        )
    return "\n".join(parts)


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

    env_text = build_env_text(state)
    if env_text:
        segments.append(Segment("system", env_text, "env", pinned=True))

    # L0 深度回查：召回片段带 [Scope: history]，作为动态后缀段注入（受预算裁剪）
    recall_lines = state.get("recall_context") or []
    if recall_lines:
        segments.append(Segment("system", "\n".join(recall_lines), "recall"))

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
        if segment.kind in ("persona", "relation", "recall"):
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
    kept, record = trim_to_budget(segments, budget)
    # 可选 LangSmith 追踪点：上下文预算裁剪记录（未配置时 no-op）
    report_span_now("context.trim", **record, segment_count=len(segments), kept_count=len(kept))
    return _to_messages(kept)
