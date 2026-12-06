'''单用例执行器：脚本化 LLM + 主图/Done 结果收集

设计约束：
- 不修改主图源码，LLM 与工具全部通过构造参数注入；
- 确定性用例默认不访问网络（MCP 在 conftest 中被隔离）；
- 每个用例使用独立 thread_id，互不依赖。
'''
import time
import uuid
from typing import Any

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from backend.agent.history import HistoryStore
from backend.agent.memory import FactStore, VectorHit
from backend.agent.expression_driver import VALID_EMOTIONS
from backend.agent.graph.emotion import parse_emotion_tag
from backend.agent.graph.main_graph import build_main_graph
from backend.agent.graph.runner import CompanionGraphAgent
from evals.keywords import (
    FORBIDDEN_TECH_TERMS,
    TIME_MARKER_RE,
    TIME_STATE_RE,
    TIME_TAIL_RE,
)
from utils.time_utils import strip_time_markers, with_user_time

EVAL_SYSTEM_PROMPT = "你是哈达莉，请自然、简短地陪伴用户。"


class ScriptedLLM:
    '''按脚本返回固定 AIMessage，用于确定性评测

    参数：
        steps     : AIMessage / str / callable(messages) -> AIMessage
        streaming : True 时把内容切成小块通过 stream 输出，用于验证流式过滤
    '''

    def __init__(self, steps: list[Any], streaming: bool = False):
        self.steps = [self._normalize(step) for step in steps]
        self.streaming = streaming
        self.cursor = 0
        self.calls: list[list[BaseMessage]] = []
        self.bound_tool_names: list[str] = []
        if not streaming:
            # 实例属性覆盖类方法，使 AgentNode 直接回落到 invoke
            self.stream = None

    @staticmethod
    def _normalize(step: Any) -> Any:
        if isinstance(step, str):
            return AIMessage(content=step)
        return step

    def bind_tools(self, tools):
        self.bound_tool_names = [getattr(tool, "name", "") for tool in tools]
        return self

    def invoke(self, messages):
        self.calls.append(list(messages))
        if self.cursor >= len(self.steps):
            raise AssertionError(
                f"脚本化 LLM 步骤不足：已调用 {self.cursor + 1} 次，仅提供 {len(self.steps)} 步"
            )
        step = self.steps[self.cursor]
        self.cursor += 1
        return step(messages) if callable(step) else step

    def stream(self, messages):
        message = self.invoke(messages)
        content = message.content if isinstance(message.content, str) else str(message.content)
        if getattr(message, "tool_calls", None):
            raise AssertionError("含工具调用的用例请设置 streaming=False")
        for index in range(0, len(content), 2):
            yield AIMessageChunk(content=content[index:index + 2])


def _content(message: BaseMessage) -> str:
    return message.content if isinstance(message.content, str) else str(message.content)


def _last_ai(messages: list[BaseMessage]) -> AIMessage | None:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message
    return None


def _first_human(messages: list[BaseMessage]) -> HumanMessage | None:
    for message in messages:
        if isinstance(message, HumanMessage):
            return message
    return None


def _resolve_tools(case: dict) -> list:
    if case.get("use_agent_tools"):
        from backend.agent.graph.tooling import get_agent_tools
        return get_agent_tools()
    return list(case.get("tools") or [])


def _build_graph(llm: Any, tools: list):
    return build_main_graph(llm, system_prompt=EVAL_SYSTEM_PROMPT, tools=tools)


def run_case(case: dict) -> dict:
    '''执行一条用例并返回结构化结果'''
    streaming = bool(case.get("streaming"))
    steps = case.get("scripted_steps") or [case.get("scripted_reply", "")]
    llm = ScriptedLLM(steps, streaming=streaming)
    tools = _resolve_tools(case)
    graph = _build_graph(llm, tools)

    started = time.perf_counter()
    if streaming:
        agent = CompanionGraphAgent(graph=graph)
        deltas: list[str] = []
        done: dict = {}
        for kind, payload in agent.stream_chat(
            case["input"], session_id=f"eval-{uuid.uuid4().hex}"
        ):
            if kind == "delta":
                deltas.append(payload)
            elif kind == "done":
                done = payload
        messages = list(agent.messages)
        reply = done.get("reply", "")
        emotion = done.get("emotion", "")
        route = None
    else:
        config = {"configurable": {"thread_id": f"eval-{uuid.uuid4().hex}"}}
        state = {"messages": [HumanMessage(content=with_user_time(case["input"]))]}
        output = graph.invoke(state, config)
        messages = list(output.get("messages") or [])
        route = output.get("route")
        last_ai = _last_ai(messages)
        reply = strip_time_markers(_content(last_ai)) if last_ai else ""
        emotion = ""
        if last_ai is not None:
            emotion = str(last_ai.additional_kwargs.get("emotion") or "")
        if not emotion:
            emotion, _ = parse_emotion_tag(_content(last_ai)) if last_ai else ("", "")
        deltas = []

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    tool_messages = [message for message in messages if isinstance(message, ToolMessage)]
    return {
        "case_id": case["id"],
        "category": case.get("category", "unknown"),
        "input": case["input"],
        "reply": reply,
        "emotion": emotion,
        "route": route,
        "messages": messages,
        "tool_messages": tool_messages,
        "tool_names": [getattr(tool, "name", "") for tool in tools],
        # 模型实际绑定的工具（含 select_tools_for 按需追加的办公组）
        "bound_tools_actual": list(getattr(llm, "bound_tool_names", [])),
        "deltas": deltas,
        # 最后一次送入模型的完整上下文（含人格/画像/工具标签），供上下文断言
        "last_prompt": "\n".join(_content(m) for m in llm.calls[-1]) if llm.calls else "",
        "elapsed_ms": elapsed_ms,
    }


def _active_facts(store: FactStore | None) -> list[dict]:
    '''把事实库当前生效记录裁剪为断言友好的轻量字典列表'''
    if store is None:
        return []
    return [
        {
            "namespace": record["namespace"],
            "key": record["key"],
            "value": str(record["value"]),
            "version": record["version"],
        }
        for record in store.list()
    ]


def run_memory_case(case: dict, history_file: str) -> dict:
    '''执行一条记忆用例：第一实例写入历史，第二实例从 JSON 恢复后对话

    - 只断言"模型实际收到的消息"，不依赖具体模型措辞；
    - 第二实例使用全新图与 MemorySaver，模拟进程重启。
    '''
    tools = _resolve_tools(case)
    session_id = case.get("session_id") or f"eval-memory-{uuid.uuid4().hex}"

    if case.get("seed_history"):
        # 直接构造历史文件：用于回归"恢复时剥离 tool 中间消息"
        store = HistoryStore(file_path=history_file)
        store.messages = list(case["seed_history"])
        store.save()
    else:
        first_llm = ScriptedLLM(case.get("first_steps") or [])
        first_agent = CompanionGraphAgent(
            graph=_build_graph(first_llm, tools), history_file=history_file
        )
        for text in case.get("first_turns") or []:
            first_agent.chat(text, session_id=session_id)

    second_llm = ScriptedLLM(case.get("second_steps") or [])
    second_agent = CompanionGraphAgent(
        graph=_build_graph(second_llm, tools), history_file=history_file
    )
    done = second_agent.chat(case["input"], session_id=session_id)

    injected = list(second_llm.calls[0]) if second_llm.calls else []
    return {
        "case_id": case["id"],
        "category": case.get("category", "unknown"),
        "input": case["input"],
        "reply": done.get("reply", ""),
        "emotion": done.get("emotion", ""),
        "route": None,
        "messages": injected,
        "tool_messages": [m for m in injected if isinstance(m, ToolMessage)],
        "tool_names": [getattr(tool, "name", "") for tool in tools],
        "deltas": [],
        "restored_contents": [_content(m) for m in injected],
        "restored_tool_count": sum(isinstance(m, ToolMessage) for m in injected),
        "restored_tool_call_count": sum(
            1 for m in injected
            if isinstance(m, AIMessage) and getattr(m, "tool_calls", None)
        ),
        # L2 事实与前置上下文（人格 + 画像），用于 M8 记忆可靠性断言
        "facts": _active_facts(second_agent.fact_store),
        "system_contents": [_content(m) for m in injected if isinstance(m, SystemMessage)],
        "elapsed_ms": 0.0,
    }


def run_fact_case(case: dict, history_file: str) -> dict:
    '''执行一条事实提取用例：多轮对话后读取 L2 事实库

    用例字段：
        turns  : 依次发给 agent 的用户文本
        steps  : ScriptedLLM 的 AIMessage / str 序列（覆盖所有轮次的模型调用）
    返回结果额外带 ``facts``，供 ``facts_contain`` / ``facts_forbid`` 断言。
    '''
    tools = _resolve_tools(case)
    llm = ScriptedLLM(case.get("steps") or [])
    agent = CompanionGraphAgent(
        graph=_build_graph(llm, tools), history_file=history_file
    )
    session_id = case.get("session_id") or f"eval-fact-{uuid.uuid4().hex}"
    for text in case.get("turns") or []:
        agent.chat(text, session_id=session_id)

    return {
        "case_id": case["id"],
        "category": case.get("category", "unknown"),
        "input": " / ".join(case.get("turns") or []),
        "reply": "",
        "emotion": "",
        "route": None,
        "facts": _active_facts(agent.fact_store),
        "messages": [],
        "tool_messages": [],
        "tool_names": [getattr(tool, "name", "") for tool in tools],
        "deltas": [],
        "last_prompt": "",
        "elapsed_ms": 0.0,
    }


class _FixedVectorStore:
    '''固定召回结果的向量库替身：不依赖真实 embedding / LanceDB

    用例通过 ``recall_hits`` 声明命中片段，只验证「召回 → 标签 → 注入上下文」
    这一链路；真实检索行为由 ``tests/test_vector_store.py`` 覆盖。
    '''

    def __init__(self, hits: list[dict]):
        self.hits = [
            VectorHit(
                session_id=item.get("session_id", ""),
                turn_index=int(item.get("turn_index") or 0),
                role=item.get("role", "human"),
                text=item.get("text", ""),
                score=float(item.get("score") or 0.0),
            )
            for item in hits
        ]

    def search(self, query: str, top_k: int = 4, threshold: float = 0.0,
               session_id: str | None = None) -> list[VectorHit]:
        return list(self.hits)


def run_recall_case(case: dict) -> dict:
    '''执行一条 L0 深度回查用例：注入固定召回结果，断言上下文注入

    用例字段：
        recall_hits : 固定召回结果列表（session_id / turn_index / role / text / score）
    返回结果额外带 ``last_prompt`` 与 ``recall_lines``，供标签 / 截断断言。
    '''
    tools = _resolve_tools(case)
    steps = case.get("scripted_steps") or [case.get("scripted_reply", "")]
    llm = ScriptedLLM(steps)
    store = _FixedVectorStore(case.get("recall_hits") or [])
    agent = CompanionGraphAgent(graph=_build_graph(llm, tools), vector_store=store)
    done = agent.chat(case["input"], session_id=case.get("session_id") or f"eval-recall-{uuid.uuid4().hex}")

    injected = list(llm.calls[0]) if llm.calls else []
    prompt = "\n".join(_content(m) for m in injected)
    return {
        "case_id": case["id"],
        "category": case.get("category", "unknown"),
        "input": case["input"],
        "reply": done.get("reply", ""),
        "emotion": done.get("emotion", ""),
        "route": None,
        "messages": injected,
        "tool_messages": [m for m in injected if isinstance(m, ToolMessage)],
        "tool_names": [getattr(tool, "name", "") for tool in tools],
        "deltas": [],
        "last_prompt": prompt,
        "recall_lines": [line for line in prompt.split("\n") if "[Scope: history]" in line],
        "elapsed_ms": 0.0,
    }


def _fail(field: str, expected: Any, actual: Any, result: dict) -> None:
    '''统一失败信息：保留断言字段、期望值与实际值，便于从报告定位'''
    context = (
        f"case={result.get('case_id')} reply={result.get('reply')!r} "
        f"route={result.get('route')!r}"
    )
    raise AssertionError(f"[{field}] 期望={expected!r} 实际={actual!r} | {context}")


def assert_expect(result: dict, expect: dict) -> None:
    '''按用例声明逐项断言，失败信息包含断言字段、期望值与实际值'''
    if expect.get("route") is not None and result["route"] != expect["route"]:
        _fail("route", expect["route"], result["route"], result)

    if expect.get("emotion") and result["emotion"] != expect["emotion"]:
        _fail("emotion", expect["emotion"], result["emotion"], result)

    if expect.get("emotion_valid") and result["emotion"] not in VALID_EMOTIONS:
        _fail("emotion_valid", sorted(VALID_EMOTIONS), result["emotion"], result)

    messages = result["messages"]
    human = _first_human(messages)
    last_ai = _last_ai(messages)

    if expect.get("human_prefix"):
        actual = _content(human) if human is not None else None
        if not (human is not None and TIME_STATE_RE.search(actual)):
            _fail("human_prefix", "用户消息以 [YYYY-MM-DD HH:MM] 开头", actual, result)

    if expect.get("ai_suffix"):
        actual = _content(last_ai) if last_ai is not None else None
        if not (last_ai is not None and TIME_TAIL_RE.search(actual)):
            _fail("ai_suffix", "AI 消息以 [YYYY-MM-DD HH:MM] 结尾", actual, result)

    executed_tools = [message.name for message in result["tool_messages"]]
    if expect.get("tool_name") and expect["tool_name"] not in executed_tools:
        _fail("tool_name", expect["tool_name"], executed_tools, result)

    if expect.get("tool_message_count") is not None:
        expected_count = expect["tool_message_count"]
        if len(executed_tools) != expected_count:
            _fail("tool_message_count", expected_count, executed_tools, result)

    if expect.get("tool_calls_le") is not None:
        if len(executed_tools) > expect["tool_calls_le"]:
            _fail("tool_calls_le", f"工具执行次数 ≤ {expect['tool_calls_le']}",
                  executed_tools, result)

    if expect.get("no_tool_after_limit"):
        from backend.agent.graph.config import MAX_TOOL_RETRIES
        limit = MAX_TOOL_RETRIES + 1
        if len(executed_tools) > limit:
            _fail("no_tool_after_limit", f"工具执行次数 ≤ {limit}", executed_tools, result)

    if expect.get("tool_content_contains"):
        contents = [_content(message) for message in result["tool_messages"]]
        if not any(expect["tool_content_contains"] in text for text in contents):
            _fail("tool_content_contains", expect["tool_content_contains"], contents, result)

    if expect.get("tool_status_error"):
        statuses = [getattr(message, "status", None) for message in result["tool_messages"]]
        if "error" not in statuses:
            _fail("tool_status_error", "至少一条 ToolMessage.status=error", statuses, result)

    if expect.get("no_tool"):
        for forbidden in expect["no_tool"]:
            if forbidden in executed_tools:
                _fail("no_tool(executed)", forbidden, executed_tools, result)
            if forbidden in result["tool_names"]:
                _fail("no_tool(whitelist)", forbidden, result["tool_names"], result)

    if expect.get("tool_not_called"):
        for name in expect["tool_not_called"]:
            if name in executed_tools:
                _fail("tool_not_called", name, executed_tools, result)

    if expect.get("bound_tools_contain"):
        for name in expect["bound_tools_contain"]:
            if name not in result["tool_names"]:
                _fail("bound_tools_contain", name, result["tool_names"], result)

    if expect.get("bound_tools_exact") is not None:
        expected = sorted(expect["bound_tools_exact"])
        if sorted(result["tool_names"]) != expected:
            _fail("bound_tools_exact", expected, sorted(result["tool_names"]), result)

    actual_bound = result.get("bound_tools_actual") or []
    if expect.get("bound_actual_contain"):
        for name in expect["bound_actual_contain"]:
            if name not in actual_bound:
                _fail("bound_actual_contain", name, sorted(actual_bound), result)

    if expect.get("bound_actual_exact") is not None:
        expected = sorted(expect["bound_actual_exact"])
        if sorted(actual_bound) != expected:
            _fail("bound_actual_exact", expected, sorted(actual_bound), result)

    if expect.get("no_tool_messages"):
        if result["tool_messages"]:
            _fail("no_tool_messages", "无工具消息", executed_tools, result)

    if expect.get("final_contains_any"):
        if not any(word in result["reply"] for word in expect["final_contains_any"]):
            _fail("final_contains_any", expect["final_contains_any"], result["reply"], result)

    if expect.get("forbid_in_final"):
        for term in expect["forbid_in_final"]:
            if term in result["reply"]:
                _fail("forbid_in_final", f"不含 {term}", result["reply"], result)

    if expect.get("deltas_clean"):
        joined = "".join(result["deltas"])
        if TIME_MARKER_RE.search(joined):
            _fail("deltas_clean", "流式增量不含时间标记", joined, result)

    if expect.get("deltas_join_equals_reply"):
        joined = "".join(result["deltas"])
        if joined != result["reply"]:
            _fail("deltas_join_equals_reply", result["reply"], joined, result)

    if expect.get("deltas_no_emotion_tag"):
        joined = "".join(result["deltas"])
        if "[emotion" in joined:
            _fail("deltas_no_emotion_tag", "流式增量不含情绪标签", joined, result)

    if expect.get("final_clean"):
        if TIME_MARKER_RE.search(result["reply"]):
            _fail("final_clean", "最终回复不含时间标记", result["reply"], result)

    if expect.get("no_tech_terms"):
        for term in FORBIDDEN_TECH_TERMS:
            if term in result["reply"]:
                _fail("no_tech_terms", f"不含 {term}", result["reply"], result)

    if expect.get("restored_contains_all"):
        joined = "\n".join(result.get("restored_contents") or [])
        for word in expect["restored_contains_all"]:
            if word not in joined:
                _fail("restored_contains_all", word, joined, result)

    if expect.get("restored_no_tool_messages"):
        if result.get("restored_tool_count"):
            _fail("restored_no_tool_messages", 0, result.get("restored_tool_count"), result)

    if expect.get("restored_no_tool_calls"):
        if result.get("restored_tool_call_count"):
            _fail("restored_no_tool_calls", 0, result.get("restored_tool_call_count"), result)

    # ---- L2 事实断言（检查提炼结果，而非原始日志）----
    facts = result.get("facts") or []
    if expect.get("facts_contain"):
        for item in expect["facts_contain"]:
            namespace, key, value = item
            matched = any(
                fact["namespace"] == namespace
                and fact["key"] == key
                and value in fact["value"]
                for fact in facts
            )
            if not matched:
                _fail("facts_contain", item, facts, result)

    if expect.get("facts_forbid"):
        joined = "\n".join(f"{fact['key']}={fact['value']}" for fact in facts)
        for term in expect["facts_forbid"]:
            if term in joined:
                _fail("facts_forbid", f"事实库不含 {term}", joined, result)

    # ---- 前置上下文断言（人格 + 画像，用于 M8 / 人格守护）----
    system_context = "\n".join(result.get("system_contents") or [])
    if expect.get("system_context_contains"):
        for term in expect["system_context_contains"]:
            if term not in system_context:
                _fail("system_context_contains", term, system_context, result)

    if expect.get("system_context_forbid"):
        for term in expect["system_context_forbid"]:
            if term in system_context:
                _fail("system_context_forbid", f"前置上下文不含 {term}", system_context, result)

    # ---- 送入模型的上下文断言（工具标签 / 人格注入）----
    last_prompt = result.get("last_prompt", "")
    if expect.get("prompt_contains"):
        for term in expect["prompt_contains"]:
            if term not in last_prompt:
                _fail("prompt_contains", term, last_prompt, result)

    if expect.get("prompt_forbid"):
        for term in expect["prompt_forbid"]:
            if term in last_prompt:
                _fail("prompt_forbid", f"上下文不含 {term}", last_prompt, result)

    if expect.get("tool_label_in_prompt"):
        for name in expect["tool_label_in_prompt"]:
            if f"[Tool: {name}]" not in last_prompt:
                _fail("tool_label_in_prompt", f"[Tool: {name}]", last_prompt, result)

    # ---- L0 召回注入断言（[Scope: history] 标签出现 / 不出现）----
    if expect.get("recall_in_prompt") is not None:
        count = last_prompt.count("[Scope: history]")
        if expect["recall_in_prompt"] and count < 1:
            _fail("recall_in_prompt", "上下文含 [Scope: history]", last_prompt, result)
        if expect["recall_in_prompt"] is False and count > 0:
            _fail("recall_in_prompt", "上下文不含 [Scope: history]", last_prompt, result)


def run_with_retry(case: dict, runner=None) -> tuple[dict, int]:
    '''执行一条用例并按 expect 断言，失败时最多重试 max_retries 次

    阶段一约定：默认 max_retries = 0（确定性用例不重试，行为与 run_case 一致）。
    只有声明了 max_retries 的用例（如依赖真实 LLM 路由的 M2）才会重跑，
    任一次通过即算通过；实际重试次数写入报告，让不稳定用例暴露出来，
    而不是靠调低 temperature 掩盖非确定性。

    参数：
        case   : 声明式用例 dict
        runner : 可选执行器，签名同 run_case(case) -> result；默认 run_case
    返回：
        (result, retry_count)
    '''
    from evals.reporting import record_retry

    runner = runner or run_case
    max_retries = int(case.get("max_retries") or 0)
    case_id = case.get("id", "")
    last_error: AssertionError | None = None

    for attempt in range(max_retries + 1):
        result = runner(case)
        try:
            assert_expect(result, case.get("expect") or {})
        except AssertionError as exc:
            last_error = exc
            continue
        record_retry(case_id, attempt)
        return result, attempt

    record_retry(case_id, max_retries)
    if last_error is not None:
        raise last_error
    raise AssertionError(f"用例 {case_id} 未产生断言结果")
