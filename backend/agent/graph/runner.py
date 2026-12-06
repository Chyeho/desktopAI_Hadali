'''陪伴主图运行时：对 server/core 暴露与 ChatAgent 相同的最小接口

- chat()       : 一次性返回 TurnResult（内部仍会完整执行图）
- stream_chat(): 逐 token 产出 ("delta", 文本)，结束时产出 ("done", TurnResult)
- 时间注入    : 用户消息加前缀、AI 回复加后缀；对 UI 暴露的 reply 为干净文本
- 多轮上下文  : MemorySaver + thread_id=session_id；JSON 历史镜像用于重启恢复
'''
import os
import time
from typing import Any, Iterator

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from langgraph.types import Command

from backend.agent.history import HistoryStore
from backend.agent.memory import (
    FactExtractor,
    FactStore,
    VectorStore,
    format_hits,
    load_profile,
    upsert_facts,
)
from backend.agent.memory.vector_store import (
    DEFAULT_THRESHOLD,
    DEFAULT_TOP_K,
    VECTOR_INDEX_ENV,
)
from backend.agent.turn import TurnResult
from backend.core.tracing import report_span_now
from backend.agent.graph.emotion import (
    EmotionStreamFilter,
    parse_emotion_tag,
    strip_stage_directions,
)
from backend.agent.graph.main_graph import build_main_graph
from backend.agent.graph.tooling import mcp_status_snapshot
from utils.logger_handler import logger
from utils.time_utils import (
    DEFAULT_TIME_FORMAT,
    TimeMarkerStreamFilter,
    strip_time_markers,
    with_user_time,
)

# 允许把 token 转发到 UI 的节点（agent 与游戏占位节点）
STREAM_FORWARD_NODES = {"agent", "game_notice"}

# L0 自动回查开关：默认开启；评测 / 单测可设 0 关闭，保证无召回时行为与基线一致
VECTOR_RECALL_ENABLED_ENV = "VECTOR_RECALL_ENABLED"
_DISABLED_VALUES = {"0", "false", "off", "no"}


def _vector_recall_enabled() -> bool:
    '''读取 L0 自动回查开关（环境变量，默认开启）'''
    raw = os.getenv(VECTOR_RECALL_ENABLED_ENV)
    return (raw or "").strip().lower() not in _DISABLED_VALUES


def _default_vector_store(history_file: str | None) -> VectorStore | None:
    '''按历史文件目录推导索引目录；VECTOR_INDEX_PATH 可覆盖；关闭时返回 None'''
    if not _vector_recall_enabled():
        return None
    path = os.getenv(VECTOR_INDEX_ENV)
    if not path and history_file:
        path = os.path.join(os.path.dirname(history_file) or ".", "vector_index")
    if not path:
        return None
    return VectorStore(path)


def _clean_history(messages: list[BaseMessage]) -> list[BaseMessage]:
    '''剔除工具中间消息并清洗 AI 回复开头的情绪标签

    OpenAI 协议要求 role=tool 的消息必须紧跟在带 tool_calls 的 assistant
    消息之后。JSON 镜像裁剪可能截断这对消息，重启后注入就会触发
    "Messages with role 'tool' must be a response to a preceding message
    with 'tool_calls'"。工具调用只是中间过程，不参与长期记忆，直接剥离。

    历史 AI 消息统一规范成 ``[emotion:xxx]\\n正文``：模型会模仿自己历史回复的
    格式，如果镜像里全是无标签回复，它就会一直不输出标签（表现为永远 neutral）。
    因此这里把 additional_kwargs 里的情绪补回正文开头，并删除正文里的动作旁白。
    '''
    cleaned: list[BaseMessage] = []
    for m in messages:
        if isinstance(m, ToolMessage):
            continue
        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
            continue
        if isinstance(m, AIMessage) and isinstance(m.content, str):
            parsed_emotion, body = parse_emotion_tag(m.content)
            emotion = (dict(m.additional_kwargs or {})).get("emotion") or parsed_emotion
            body = strip_stage_directions(body)
            content = f"[emotion:{emotion}]\n{body}"
            if content != m.content:
                m = m.model_copy(update={"content": content})
        cleaned.append(m)
    return cleaned


def _collect_turn_metrics(new_messages: list[BaseMessage]) -> dict:
    '''从本轮新增消息中统计模型调用轮数与工具调用记录'''
    steps = sum(1 for m in new_messages if isinstance(m, AIMessage))
    tool_messages = {
        getattr(m, "tool_call_id", None): m for m in new_messages if isinstance(m, ToolMessage)
    }
    records = []
    for message in new_messages:
        if not isinstance(message, AIMessage):
            continue
        for call in getattr(message, "tool_calls", None) or []:
            tool_message = tool_messages.get(call.get("id"))
            records.append({
                "name": call.get("name", ""),
                "args": call.get("args", {}) or {},
                "ok": getattr(tool_message, "status", None) != "error",
                "duration_ms": 0.0,
            })
    return {"steps": max(steps, 1), "tool_calls": records}


class CompanionGraphAgent:
    '''LangGraph 陪伴引擎

    与 ChatAgent 的差异：
    - 不做模式路由，mode_config 固定为 emotion；
    - 输出契约为「情绪标签前缀 + 纯文本」，标签解析后剥离。
    '''

    mode_config = {"name": "emotion", "display_name": "情感陪伴"}

    def __init__(self, llm: Any = None, system_prompt: str | None = None,
                 graph: Any = None, time_format: str | None = None,
                 history_file: str | None = None,
                 fact_store: FactStore | None = None,
                 fact_extractor: FactExtractor | None = None,
                 vector_store: VectorStore | None = None):
        self.time_format = time_format or os.getenv("GRAPH_TIME_FORMAT") or DEFAULT_TIME_FORMAT
        self.graph = graph or build_main_graph(llm, system_prompt, time_format=self.time_format)
        # JSON 历史镜像：用于进程重启后恢复；为空时纯内存运行
        self.history = HistoryStore(file_path=history_file) if history_file else None
        # L2 事实库：显式注入优先；否则与历史镜像同目录（chat_history/facts.json），
        # 纯内存运行（无 history_file）时不落盘，避免测试污染真实数据
        if fact_store is not None:
            self.fact_store = fact_store
        elif history_file:
            facts_path = os.path.join(os.path.dirname(history_file) or ".", "facts.json")
            self.fact_store = FactStore(facts_path)
        else:
            self.fact_store = None
        self.fact_extractor = fact_extractor or FactExtractor()
        # L0 向量库：显式注入优先（评测用固定召回）；否则按历史文件目录自动创建。
        # 纯内存运行且未注入时关闭回查，避免测试污染真实索引。
        self.vector_store = (
            vector_store if vector_store is not None else _default_vector_store(history_file)
        )
        # 当前线程的消息镜像（与 checkpointer 内容保持一致，便于调试与统计）
        self.messages: list[BaseMessage] = []
        # 已完成历史注入的 thread_id，避免重复注入
        self._restored_threads: set[str] = set()
        # 每个会话已写入 L0 索引的消息数，避免重复索引与跨进程重复写入
        self._indexed_counts: dict[str, int] = {}

    def set_mode(self, mode_name: str) -> None:
        '''单模式引擎：保留接口兼容，切换请求只记录日志'''
        logger.info(f"[graph.runner]单模式引擎，忽略模式切换请求：{mode_name}")

    @staticmethod
    def _config(session_id: str) -> dict:
        '''LangGraph 运行配置：thread_id 即会话 ID'''
        return {"configurable": {"thread_id": session_id}}

    def _prepare_turn(self, session_id: str, user_input: str,
                      tts_status: str = "ready") -> tuple[dict, int]:
        '''构造本轮输入状态：首次注入 JSON 历史，用户消息加时间前缀

        返回 (state, base_len)；base_len 用于从最终消息列表中切出本轮新增消息。
        '''
        prior: list[BaseMessage] = []
        if session_id not in self._restored_threads:
            self._restored_threads.add(session_id)
            if self.history is not None:
                prior = _clean_history([
                    m for m in self.history.messages if not isinstance(m, SystemMessage)
                ])
            self.messages = list(prior)
            if prior:
                logger.info(f"[graph.runner]会话 {session_id} 从 JSON 恢复 {len(prior)} 条历史")

        # 恢复的历史视为「已索引」，避免进程重启后重复写入 L0
        self._indexed_counts.setdefault(session_id, len(prior))

        human = HumanMessage(content=with_user_time(user_input, fmt=self.time_format))
        base_len = len(self.messages) + 1
        # L2 画像每轮刷新注入（改口后当轮即可生效）；task_* 显式置空以清空上轮任务作用域
        profile = load_profile(self.fact_store) if self.fact_store is not None else None
        # L0 深度回查：按本轮用户输入检索久远片段，带 [Scope: history] 注入后缀动态段
        recall_context = self._recall(session_id, user_input)
        state = {
            "messages": [*prior, human],
            "route": "chat",
            "game_request": None,
            "memory_context": profile or None,
            "recall_context": recall_context or None,
            "task_brief": None,
            "task_scope": None,
            # 环境状态只进 state 与提示词，不写 JSON 镜像（D14）
            "tts_status": tts_status or "ready",
            "mcp_status": mcp_status_snapshot(),
        }
        return state, base_len

    def _recall(self, session_id: str, user_input: str) -> list[str]:
        '''检索 L0 召回片段；索引不可用或异常时返回空列表，不阻断对话'''
        if self.vector_store is None:
            return []
        try:
            hits = self.vector_store.search(
                user_input,
                top_k=DEFAULT_TOP_K,
                threshold=DEFAULT_THRESHOLD,
                session_id=session_id,
            )
            return format_hits(hits)
        except Exception as e:
            logger.warning(f"[graph.runner]L0 召回失败，本轮跳过：{e}")
            return []

    def _mirror_history(self, messages: list[BaseMessage],
                        session_id: str | None = None) -> None:
        '''把图状态镜像到 JSON 文件（裁剪由 HistoryStore 负责）

        顺序对应架构 §3.4：先用 FactExtractor 从本轮消息（含工具结果）提炼
        有价值的事实写入 L2，再剥离工具中间消息写镜像和 L0 向量索引。原始
        ToolMessage 仍按现状剥离，M6「恢复时无 role=tool 非法请求」不回退。
        '''
        self.messages = list(messages)
        self._record_facts(messages)
        self._index_turns(session_id, messages)
        if self.history is None:
            return
        try:
            self.history.replace(_clean_history(self.messages))
        except Exception as e:
            logger.error(f"[graph.runner]历史镜像写入失败：{str(e)}")

    def _index_turns(self, session_id: str | None, messages: list[BaseMessage]) -> None:
        '''把本轮新增的 human / ai 消息写入 L0 索引；异常不阻断对话

        只索引 ``_indexed_counts`` 之后的新消息：恢复的历史视为已存在，
        避免进程重启后重复写入；工具 / 系统消息不入库。
        '''
        if self.vector_store is None or not session_id:
            return
        try:
            cleaned = _clean_history(messages)
            start = self._indexed_counts.get(session_id, 0)
            if start >= len(cleaned):
                return
            pending = cleaned[start:]
            humans = sum(1 for m in cleaned[:start] if isinstance(m, HumanMessage))
            hcount = humans
            buckets: dict[int, list[BaseMessage]] = {}
            for message in pending:
                if isinstance(message, HumanMessage):
                    hcount += 1
                if not isinstance(message, (HumanMessage, AIMessage)):
                    continue
                turn_index = max(hcount, humans + 1)
                buckets.setdefault(turn_index, []).append(message)
            for turn_index, group in buckets.items():
                self.vector_store.add_turn(session_id, turn_index, group)
            self._indexed_counts[session_id] = len(cleaned)
            # 可选 LangSmith 追踪点：L0 向量索引写入
            report_span_now("memory.vector_index", session_id=session_id,
                            pending=len(pending), turns=len(buckets))
        except Exception as e:
            logger.warning(f"[graph.runner]L0 索引写入失败，本轮跳过：{e}")

    def _record_facts(self, messages: list[BaseMessage]) -> None:
        '''把消息中可提炼的事实归档到 L2；事实库异常不阻断对话'''
        if self.fact_store is None:
            return
        try:
            facts = self.fact_extractor.extract(messages)
            if facts:
                upsert_facts(self.fact_store, facts)
                # 可选 LangSmith 追踪点：L2 事实写入 / 覆盖
                report_span_now("memory.facts", written=len(facts))
        except Exception as e:
            logger.error(f"[graph.runner]事实提炼/归档失败：{str(e)}")

    def _build_result(self, messages: list[BaseMessage], new_messages: list[BaseMessage],
                      started_at: float) -> TurnResult:
        '''把图执行结果转换为 TurnResult（reply 剥离所有时间标记）'''
        last = messages[-1] if messages else None
        content = getattr(last, "content", "") if last is not None else ""
        content = content if isinstance(content, str) else str(content)
        # 无论 additional_kwargs 是否已带 emotion，都重新解析并剥离开头标签，
        # 保证 text.done 下发的 reply 是干净正文（防止标签泄漏到 UI）
        parsed_emotion, clean_content = parse_emotion_tag(content)
        emotion = (getattr(last, "additional_kwargs", None) or {}).get("emotion") or parsed_emotion
        metrics = _collect_turn_metrics(new_messages)

        return {
            "emotion": emotion,
            "reply": strip_time_markers(clean_content),
            "mode": self.mode_config["name"],
            "steps": metrics["steps"],
            "tool_calls": metrics["tool_calls"],
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 2),
        }

    def chat(self, user_input: str, session_id: str = "default",
             tts_status: str = "ready") -> TurnResult:
        '''处理一轮用户输入，返回结构化回合结果'''
        started_at = time.perf_counter()
        state, base_len = self._prepare_turn(session_id, user_input, tts_status=tts_status)

        result = self.graph.invoke(state, self._config(session_id))
        all_messages = list(result.get("messages") or self.messages)
        new_messages = all_messages[base_len:]
        self._mirror_history(all_messages, session_id)

        return self._build_result(all_messages, new_messages, started_at)

    def stream_chat(self, user_input: str, session_id: str = "default",
                    tts_status: str = "ready") -> Iterator[tuple[str, Any]]:
        '''流式处理一轮用户输入

        产出：
            ("delta", str)        : 已过滤情绪标签的增量文本
            ("done", TurnResult)  : 本轮最终结果（reply 不含时间戳）
            ("approval", dict)    : 敏感工具挂起，等待 /v1/approval 恢复
        '''
        started_at = time.perf_counter()
        state, base_len = self._prepare_turn(session_id, user_input, tts_status=tts_status)
        config = self._config(session_id)

        filter_ = EmotionStreamFilter()
        time_filter = TimeMarkerStreamFilter()
        final_state: dict | None = None

        for mode, payload in self.graph.stream(
            state, config, stream_mode=["messages", "values"]
        ):
            if mode == "messages":
                chunk, metadata = payload
                # 只转发面向用户的节点 token，避免把系统提示词等内部消息暴露给 UI
                if metadata.get("langgraph_node") not in STREAM_FORWARD_NODES:
                    continue
                content = chunk.content if isinstance(chunk.content, str) else ""
                # 先剔除时间标记（含节点最终消息补发的后缀），再处理情绪标签
                content = time_filter.feed(content)
                if not content:
                    continue
                delta = filter_.feed(content)
                if delta:
                    yield ("delta", delta)
            elif mode == "values":
                final_state = payload

        tail = time_filter.flush()
        if tail:
            tail = filter_.feed(tail)
        tail += filter_.flush()
        if tail:
            yield ("delta", tail)

        if final_state is None:
            logger.warning("[graph.runner]流式未拿到最终状态，回落一次性 invoke")
            final_state = self.graph.invoke(state, config)

        all_messages = list(final_state.get("messages") or self.messages)
        new_messages = all_messages[base_len:]

        interrupts = final_state.get("__interrupt__") or []
        if interrupts:
            # 敏感工具审批：镜像历史后把挂起信息交给路由，由 /v1/approval 恢复
            self._mirror_history(all_messages, session_id)
            yield ("approval", getattr(interrupts[0], "value", interrupts[0]))
            return

        self._mirror_history(all_messages, session_id)
        yield ("done", self._build_result(all_messages, new_messages, started_at))

    def resume(self, session_id: str, approved: bool,
               modified_args: dict | None = None) -> TurnResult:
        '''恢复被敏感工具审批挂起的回合

        批准 → 从断点继续执行工具并生成回复；拒绝 → 由 agent 生成人格化说明。
        没有待审批断点时抛 ValueError（路由映射为 400）。
        '''
        started_at = time.perf_counter()
        config = self._config(session_id)
        snapshot = self.graph.get_state(config)
        if not getattr(snapshot, "next", None):
            raise ValueError("当前会话没有待审批的工具调用")

        base_len = len(self.messages)
        decision: dict[str, Any] = {"approved": bool(approved)}
        if approved and modified_args:
            decision["modified_args"] = modified_args

        result = self.graph.invoke(Command(resume=decision), config)
        all_messages = list(result.get("messages") or self.messages)
        new_messages = all_messages[base_len:]
        self._mirror_history(all_messages, session_id)
        return self._build_result(all_messages, new_messages, started_at)
