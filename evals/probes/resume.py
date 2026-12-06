'''M7 打断恢复探针：工具调用间 `interrupt()` → `Command(resume=...)` 恢复

断言已完成的工具不重放、无重复副作用（副作用计数）、最终回复人格段仍在（D8）。
'''
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.types import Command

from backend.agent.graph import approval
from backend.agent.graph.main_graph import build_main_graph


class _ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls.append(list(messages))
        return self.responses.pop(0)


def _counting_tool(name: str, counter: list):
    def _impl(tag: str = "") -> str:
        """计数工具：记录调用参数（探针用）"""
        counter.append(tag)
        return f"done:{tag}"

    _impl.__name__ = name
    return tool(_impl)


def run_resume_case(case: dict) -> dict:
    '''执行一条打断恢复用例，返回副作用计数与最终回复'''
    counter_a: list = []
    counter_b: list = []
    tool_a = _counting_tool("resume_tool_a", counter_a)
    tool_b = _counting_tool("resume_tool_b", counter_b)

    llm = _ScriptedLLM(case["scripted_steps"])
    graph = build_main_graph(llm, system_prompt="", tools=[tool_a, tool_b])

    old_sensitive = approval.SENSITIVE_TOOLS
    approval.SENSITIVE_TOOLS = set(case.get("sensitive") or [])
    try:
        config = {"configurable": {"thread_id": case["id"]}}
        first = graph.invoke(
            {"messages": [HumanMessage(content=case.get("input", "帮我处理一下"))]},
            config,
        )
        interrupted = bool(first.get("__interrupt__"))
        final = first
        if interrupted:
            final = graph.invoke(
                Command(resume=case.get("resume", {"approved": True})), config
            )
    finally:
        approval.SENSITIVE_TOOLS = old_sensitive

    messages = final.get("messages") or []
    reply = getattr(messages[-1], "content", "") if messages else ""
    return {
        "interrupted": interrupted,
        "tool_a_calls": len(counter_a),
        "tool_b_calls": len(counter_b),
        "final_reply": reply,
    }
