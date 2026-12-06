'''陪伴主图的 agent 节点

- 每轮按用户文本选择工具（select_tools_for），bind_tools 后调用模型；
- 模型请求工具时原样返回 AIMessage（由 ToolNode 执行）；
- 无 tool_calls 时解析并剥离情绪标签，追加时间后缀，情绪写入 additional_kwargs；
- 模型支持 stream 时用 stream 聚合，使 LangGraph 的 messages 流式模式能逐 token 输出。
'''
import json
from typing import Any

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from backend.agent.context.builder import build_context
from backend.agent.graph.config import (
    MAX_TOOL_RETRIES,
    TOOL_RETRY_EXHAUSTED_HINT,
    TOOL_RETRY_EXHAUSTED_REPLY,
)
from backend.agent.graph.emotion import parse_emotion_tag, strip_stage_directions
from backend.agent.graph.state import AgentState
from backend.agent.graph.tooling import get_agent_tools, select_tools_for
from backend.core.tracing import report_span_now, trace_span
from utils.logger_handler import logger
from utils.prompt_loader import load_graph_prompt
from utils.time_utils import (
    DEFAULT_TIME_FORMAT,
    strip_time_markers,
    strip_user_time,
    with_reply_time,
)


def _last_user_text(messages: list[BaseMessage]) -> str:
    '''取最近一条用户消息文本（剥离时间前缀），用于工具分组'''
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            content = message.content if isinstance(message.content, str) else str(message.content)
            return strip_user_time(content)
    return ""


def _is_retryable_tool_error(message: ToolMessage) -> bool:
    '''判断一条 ToolMessage 是否为结构化可重试错误（D4）'''
    content = message.content if isinstance(message.content, str) else ""
    if not content:
        return False
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(data, dict) and data.get("retryable") is True and "error_type" in data


def _retryable_error_count(messages: list[BaseMessage]) -> int:
    '''统计当前轮次（最近一条用户消息之后）的可重试工具错误数'''
    count = 0
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, ToolMessage) and _is_retryable_tool_error(message):
            count += 1
    return count


def _merge_chunks(chunks: list[AIMessageChunk]) -> AIMessageChunk:
    '''把流式分片合并成一条消息'''
    merged = chunks[0]
    for chunk in chunks[1:]:
        merged = merged + chunk
    return merged


def invoke_llm(llm: Any, messages: list[BaseMessage]) -> Any:
    '''优先使用 stream 聚合（兼容 LangGraph messages 流式模式），失败回落 invoke'''
    stream = getattr(llm, "stream", None)
    if callable(stream):
        try:
            chunks = list(stream(messages))
        except Exception as e:
            logger.warning(f"[graph.llm]流式调用失败，回落 invoke：{str(e)}")
        else:
            if chunks:
                return _merge_chunks(chunks)
    return llm.invoke(messages)


def to_ai_message(message: Any) -> AIMessage:
    '''把聚合后的 AIMessageChunk 归一化为 AIMessage'''
    if not isinstance(message, AIMessageChunk):
        return message
    return AIMessage(
        content=message.content,
        tool_calls=message.tool_calls or [],
        additional_kwargs=dict(message.additional_kwargs),
        id=message.id,
    )


def finalize_reply(message: AIMessage, time_format: str = DEFAULT_TIME_FORMAT) -> AIMessage:
    '''解析情绪标签、清除正文旁白/时间标记并追加时间后缀，返回最终回复消息

    状态里保存的是剥离标签后的干净正文（UI 直接可展示）；历史上下文注入时
    由 _with_emotion_examples 再补回 ``[emotion:xxx]`` 前缀作为格式示例。
    '''
    content = message.content if isinstance(message.content, str) else str(message.content)
    emotion, clean_reply = parse_emotion_tag(content)
    # 兜底：模型仍可能违反提示词输出“（脸红）”这类动作旁白，直接删除
    clean_reply = strip_stage_directions(clean_reply)
    first_line = content.strip().splitlines()[0] if content.strip() else ""
    logger.info(f"[graph.agent]情绪解析：{emotion}｜原文首行：{first_line[:40]!r}")
    return AIMessage(
        content=with_reply_time(strip_time_markers(clean_reply), fmt=time_format),
        additional_kwargs={**dict(message.additional_kwargs), "emotion": emotion},
        id=message.id,
    )


def _with_emotion_examples(messages: list[BaseMessage]) -> list[BaseMessage]:
    '''给上下文里的历史 AI 消息补上情绪标签前缀

    模型会模仿上下文中自己历史回复的格式。图状态里保存的是剥离标签后的
    正文，若直接注入，模型会逐渐不再输出标签（表现为永远 neutral）。
    这里只修改送入模型的副本，不改状态与用户可见回复。
    '''
    result: list[BaseMessage] = []
    for message in messages:
        if (isinstance(message, AIMessage) and isinstance(message.content, str)
                and message.content and not getattr(message, "tool_calls", None)):
            emotion, body = parse_emotion_tag(message.content)
            if body == message.content:  # 原文没有标签
                emotion = (dict(message.additional_kwargs or {})).get("emotion") or emotion
                message = message.model_copy(
                    update={"content": f"[emotion:{emotion}]\n{message.content}"}
                )
        result.append(message)
    return result


class AgentNode:
    '''陪伴 agent 节点：注入系统提示词、绑定工具并调用模型'''

    def __init__(self, llm: Any, system_prompt: str | None = None,
                 tools: list | None = None,
                 time_format: str = DEFAULT_TIME_FORMAT):
        self.llm = llm
        if system_prompt is None:
            try:
                system_prompt = load_graph_prompt()
            except Exception as e:
                # 提示词缺失不阻断对话，保持与旧行为一致
                logger.warning(f"[graph.agent]系统提示词加载失败：{str(e)}")
                system_prompt = ""
        self.system_prompt = system_prompt
        self.tools = get_agent_tools() if tools is None else list(tools)
        self.time_format = time_format

    def __call__(self, state: AgentState) -> dict:
        raw_messages: list[BaseMessage] = list(state.get("messages") or [])
        # 上下文装配：人格 + 画像前置 / 关系摘要中段 / 对话+工具后缀（系统提示词不写 state）
        profile = state.get("memory_context") or None
        context = build_context(state, system_prompt=self.system_prompt or "", profile=profile)
        # 历史 AI 回复补回情绪标签作为格式示例，避免模型模仿无标签历史
        context = _with_emotion_examples(context)

        # 错误自愈：本轮可重试错误超限后不再提供工具，只让人格化说明（T2 / D4）
        retry_errors = _retryable_error_count(raw_messages)
        over_limit = retry_errors > MAX_TOOL_RETRIES
        tools = select_tools_for(_last_user_text(raw_messages), self.tools)
        if over_limit:
            tools = []
            context = [*context, SystemMessage(content=TOOL_RETRY_EXHAUSTED_HINT)]
            logger.warning(
                f"[graph.agent]工具重试超过上限（{retry_errors}>{MAX_TOOL_RETRIES}），"
                "停止调用工具并转人格化说明"
            )

        llm_with_tools = self.llm.bind_tools(tools) if tools else self.llm
        # 可选 LangSmith 追踪点：agent 模型调用（工具数 / 可重试错误数）
        with trace_span("agent.llm", tool_count=len(tools), retry_errors=retry_errors):
            ai_message = to_ai_message(invoke_llm(llm_with_tools, context))

        tool_calls = getattr(ai_message, "tool_calls", None)
        if tool_calls and over_limit:
            # 模型无视“不提供工具”时强制兜底，保证工具调用有界（≤3）
            ai_message = AIMessage(content=TOOL_RETRY_EXHAUSTED_REPLY, id=ai_message.id)
            tool_calls = None
        if tool_calls:
            # 工具轮次不追加时间、不解析情绪，交给 ToolNode 执行；
            # 同时写入任务级临时作用域（task_brief / task_scope），回合结束由 runner 清空
            tool_names = [call.get("name") for call in tool_calls]
            brief = _last_user_text(raw_messages)
            logger.info(f"[graph.agent]请求工具：{tool_names}")
            report_span_now("agent.tool_call", tools=tool_names, retry_errors=retry_errors)
            return {
                "messages": [ai_message],
                "task_brief": brief,
                "task_scope": {"task": brief, "tools": tool_names},
            }

        logger.info(f"[graph.agent]最终回复，工具：{[t.name for t in tools]}")
        report_span_now("agent.reply", tool_count=len(tools), retry_errors=retry_errors)
        return {"messages": [finalize_reply(ai_message, self.time_format)]}
