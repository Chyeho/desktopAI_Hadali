"""单元测试：敏感工具 HITL 审批与断点恢复（T1）

覆盖：批准执行 / 拒绝不执行 / 修改参数后执行 / 恢复后不重放已完成工具 /
未配置敏感名单时行为等价现状（D2、D8）。
"""
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command
import pytest

from backend.agent.graph import approval as approval_mod
from backend.agent.graph.approval import route_after_approval
from backend.agent.graph.main_graph import build_main_graph
from backend.agent.graph.runner import CompanionGraphAgent

CFG = {"configurable": {"thread_id": "approval-thread"}}


class _ScriptedLLM:
    """按脚本依次返回 AIMessage（不使用 stream，走 invoke 回落路径）"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls.append(list(messages))
        return self.responses.pop(0)


def _counting_tool(name: str, counter: list):
    """生成一个把调用记录进 counter 的本地工具（无副作用、无网络）"""

    def _impl(action: str = "x") -> str:
        """计数工具：记录调用参数（测试用）"""
        counter.append(action)
        return f"done:{action}"

    _impl.__name__ = name
    return tool(_impl)


def _build(tool_obj, responses):
    llm = _ScriptedLLM(responses)
    graph = build_main_graph(llm, system_prompt="", tools=[tool_obj])
    return graph, llm


def _state(text: str = "帮我处理一下", tool_name: str = "_counted", args=None):
    return {
        "messages": [
            HumanMessage(content=text),
            AIMessage(content="", tool_calls=[
                {"name": tool_name, "args": args or {"action": "a"}, "id": "c1"},
            ]),
        ]
    }


class TestApprovalFlow:
    def test_no_sensitive_tool_passes_through(self, monkeypatch):
        """未配置敏感名单：直接执行工具，图不挂起（行为等价现状）"""
        monkeypatch.setattr(approval_mod, "SENSITIVE_TOOLS", set())
        counter: list = []
        graph, _ = _build(
            _counting_tool("_counted", counter),
            [
                AIMessage(content="", tool_calls=[
                    {"name": "_counted", "args": {"action": "a"}, "id": "c1"},
                ]),
                AIMessage(content="办好了。"),
            ],
        )

        result = graph.invoke(
            {"messages": [HumanMessage(content="帮我处理一下")]}, CFG
        )

        assert "__interrupt__" not in result
        assert counter == ["a"]

    def test_approve_executes_tool(self, monkeypatch):
        counter: list = []
        monkeypatch.setattr(approval_mod, "SENSITIVE_TOOLS", {"_counted"})
        graph, llm = _build(
            _counting_tool("_counted", counter),
            [
                AIMessage(content="", tool_calls=[
                    {"name": "_counted", "args": {"action": "a"}, "id": "c1"},
                ]),
                AIMessage(content="办好了。"),
            ],
        )

        result = graph.invoke(_state(), CFG)

        assert "__interrupt__" in result
        assert counter == []  # 挂起时尚未执行
        interrupt_value = result["__interrupt__"][0].value
        assert interrupt_value["tool"] == "_counted"
        assert interrupt_value["args"] == {"action": "a"}

        resumed = graph.invoke(Command(resume={"approved": True}), CFG)
        assert counter == ["a"]
        assert resumed["messages"][-1].content.startswith("办好了。")
        assert len(llm.calls) == 2  # 挂起不重复调用模型

    def test_reject_skips_tool(self, monkeypatch):
        counter: list = []
        monkeypatch.setattr(approval_mod, "SENSITIVE_TOOLS", {"_counted"})
        graph, llm = _build(
            _counting_tool("_counted", counter),
            [
                AIMessage(content="", tool_calls=[
                    {"name": "_counted", "args": {"action": "a"}, "id": "c1"},
                ]),
                AIMessage(content="好的，那这次先不做啦。"),
            ],
        )

        graph.invoke(_state(), CFG)
        resumed = graph.invoke(Command(resume={"approved": False}), CFG)

        assert counter == []  # 拒绝不执行
        tool_msgs = [m for m in resumed["messages"] if isinstance(m, ToolMessage)]
        assert len(tool_msgs) == 1
        assert tool_msgs[0].status == "error"
        assert resumed["messages"][-1].content.startswith("好的，那这次先不做啦。")
        assert len(llm.calls) == 2

    def test_modified_args_applied(self, monkeypatch):
        counter: list = []
        monkeypatch.setattr(approval_mod, "SENSITIVE_TOOLS", {"_counted"})
        graph, _ = _build(
            _counting_tool("_counted", counter),
            [
                AIMessage(content="", tool_calls=[
                    {"name": "_counted", "args": {"action": "a"}, "id": "c1"},
                ]),
                AIMessage(content="按新参数做好了。"),
            ],
        )

        graph.invoke(_state(), CFG)
        resumed = graph.invoke(
            Command(resume={"approved": True, "modified_args": {"action": "b"}}),
            CFG,
        )

        assert counter == ["b"]
        assert resumed["messages"][-1].content.startswith("按新参数做好了。")

    def test_completed_tool_not_replayed_after_resume(self, monkeypatch):
        """断点前已完成的工具在恢复后不重放（副作用计数为 1）"""
        counter_a: list = []
        counter_b: list = []
        tool_a = _counting_tool("_a", counter_a)
        tool_b = _counting_tool("_b", counter_b)
        monkeypatch.setattr(approval_mod, "SENSITIVE_TOOLS", {"_b"})

        llm = _ScriptedLLM([
            AIMessage(content="", tool_calls=[
                {"name": "_a", "args": {"action": "a1"}, "id": "c1"},
            ]),
            AIMessage(content="", tool_calls=[
                {"name": "_b", "args": {"action": "b1"}, "id": "c2"},
            ]),
            AIMessage(content="两步都完成了。"),
        ])
        graph = build_main_graph(llm, system_prompt="", tools=[tool_a, tool_b])

        result = graph.invoke(
            {"messages": [HumanMessage(content="帮我处理两件事")]}, CFG
        )
        assert "__interrupt__" in result
        assert counter_a == ["a1"]   # 第一个工具已执行
        assert counter_b == []       # 第二个工具待审批

        resumed = graph.invoke(Command(resume={"approved": True}), CFG)
        assert counter_a == ["a1"]   # 不重放
        assert counter_b == ["b1"]
        assert resumed["messages"][-1].content.startswith("两步都完成了。")


class TestRouteAfterApproval:
    def test_defaults_to_tools(self):
        assert route_after_approval({}) == "tools"
        assert route_after_approval({"approval_decision": "tools"}) == "tools"
        assert route_after_approval({"approval_decision": "agent"}) == "agent"


class TestSensitiveServicePrefix:
    """windows-mcp 等敏感服务按前缀整组纳入审批"""

    def test_prefix_matches_any_tool_of_service(self):
        assert approval_mod.is_sensitive_tool("windows-mcp_Launch-Tool") is True
        assert approval_mod.is_sensitive_tool("windows-mcp_Click-Tool") is True
        assert approval_mod.is_sensitive_tool("get_weather") is False
        assert approval_mod.is_sensitive_tool("") is False

    def test_prefix_tool_interrupts_graph(self, monkeypatch):
        monkeypatch.setattr(approval_mod, "SENSITIVE_TOOLS", set())
        counter: list = []
        name = "windows-mcp_Click-Tool"
        graph, _ = _build(
            _counting_tool(name, counter),
            [
                AIMessage(content="", tool_calls=[
                    {"name": name, "args": {"action": "a"}, "id": "c1"},
                ]),
                AIMessage(content="已经点好了。"),
            ],
        )

        result = graph.invoke(
            {"messages": [HumanMessage(content="帮我点一下")]}, CFG
        )

        assert "__interrupt__" in result
        assert counter == []   # 挂起时尚未执行
        interrupt_value = result["__interrupt__"][0].value
        assert interrupt_value["tool"] == name


class TestRunnerApproval:
    """Runner 层：流式回合挂起 → resume 恢复为完整结果"""

    def test_stream_surfaces_approval_and_resume_continues(self, monkeypatch):
        monkeypatch.setattr(approval_mod, "SENSITIVE_TOOLS", set())
        counter: list = []
        name = "windows-mcp_Click-Tool"
        llm = _ScriptedLLM([
            AIMessage(content="", tool_calls=[
                {"name": name, "args": {"action": "a"}, "id": "c1"},
            ]),
            AIMessage(content="已经点好了。"),
        ])
        graph = build_main_graph(llm, system_prompt="", tools=[_counting_tool(name, counter)])
        agent = CompanionGraphAgent(graph=graph)

        events = list(agent.stream_chat("帮我点一下", session_id="runner-approval"))
        approvals = [event for event in events if event[0] == "approval"]
        assert len(approvals) == 1
        assert approvals[0][1]["tool"] == name
        assert counter == []   # 挂起时未执行

        result = agent.resume("runner-approval", approved=True)
        assert counter == ["a"]
        assert result["reply"].startswith("已经点好了。")

    def test_resume_without_pending_raises(self):
        llm = _ScriptedLLM([AIMessage(content="你好。")])
        graph = build_main_graph(llm, system_prompt="", tools=[])
        agent = CompanionGraphAgent(graph=graph)

        with pytest.raises(ValueError):
            agent.resume("no-pending", approved=True)
