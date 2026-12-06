'''情感陪伴主图

拓扑（P5）：
    START → perception_gate
    perception_gate ──(game)──> game_subgraph → END
    perception_gate ──(chat)──> agent ⇄ tools → END
'''
import json
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from backend.agent.graph.agent_node import AgentNode
from backend.agent.graph.approval import approval_node, route_after_approval
from backend.agent.graph.game_subgraph import build_game_subgraph
from backend.agent.graph.perception import perception_node
from backend.agent.graph.state import AgentState
from backend.agent.graph.tooling import get_agent_tools
from backend.core.tracing import report_span_now
from utils.time_utils import DEFAULT_TIME_FORMAT


def route_after_perception(state: AgentState) -> str:
    '''感知门控后的条件边：返回 chat / game'''
    return state.get("route") or "chat"


def structured_tool_error(exc: Exception) -> str:
    '''工具异常 → 结构化错误文本（JSON），供 agent 判定可重试性（D4）

    仍以 ToolMessage 承载，保持 `runner._clean_history()` 与 M4 / M6 断言可用。
    '''
    return json.dumps(
        {
            "error_type": type(exc).__name__,
            "message": str(exc),
            "retryable": True,
        },
        ensure_ascii=False,
    )


def build_main_graph(llm: Any, system_prompt: str | None = None,
                     tools: list | None = None,
                     time_format: str = DEFAULT_TIME_FORMAT,
                     checkpointer: Any = None):
    '''构建并编译陪伴主图

    参数：
        llm          : 已配置好的聊天模型（支持 bind_tools / invoke，可选 stream）
        system_prompt: 可选，覆盖默认提示词文件
        tools        : 可选，覆盖默认 agent_tools（测试注入用）
        time_format  : AI 回复时间后缀格式
        checkpointer : 检查点存储；默认 MemorySaver，配合 thread_id 维持多轮上下文
    '''
    agent_tools = get_agent_tools() if tools is None else list(tools)

    builder = StateGraph(AgentState)

    builder.add_node("perception_gate", perception_node)
    builder.add_node("agent", AgentNode(llm, system_prompt, agent_tools, time_format))
    # 敏感工具审批：命中白名单才挂起，普通工具透传（见 execution T1）
    builder.add_node("approval", approval_node)
    # 工具异常转结构化 ToolMessage（不中断图），由 agent 判定是否重试
    tool_node = ToolNode(agent_tools, handle_tool_errors=structured_tool_error)

    def tools_node(state: AgentState) -> dict:
        '''ToolNode 包装：保留工具执行追踪点（可选 LangSmith，未配置为 no-op）'''
        messages = list(state.get("messages") or [])
        calls = getattr(messages[-1], "tool_calls", None) if messages else None
        report_span_now("tools.execute", tool_count=len(calls or []))
        return tool_node.invoke(state)

    builder.add_node("tools", tools_node)
    # 游戏占位子图（与主图共享状态和 checkpointer）
    builder.add_node("game_subgraph", build_game_subgraph(llm, time_format))

    builder.add_edge(START, "perception_gate")
    builder.add_conditional_edges(
        "perception_gate",
        route_after_perception,
        {"chat": "agent", "game": "game_subgraph"},
    )
    builder.add_edge("game_subgraph", END)
    # 有 tool_calls → approval → tools → agent；无 tool_calls → END
    builder.add_conditional_edges("agent", tools_condition, {"tools": "approval", END: END})
    builder.add_conditional_edges(
        "approval", route_after_approval, {"tools": "tools", "agent": "agent"}
    )
    builder.add_edge("tools", "agent")

    return builder.compile(checkpointer=checkpointer or MemorySaver())
