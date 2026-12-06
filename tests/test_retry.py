"""单元测试：结构化工具错误与有限次自愈重试（T2 / D4）

覆盖：结构化错误格式、重试上限（首次 + 2 次）、超限后不再调用工具、
人格化兜底、错误不进 JSON 历史镜像。
"""
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from backend.agent.graph.main_graph import build_main_graph
from backend.agent.graph.runner import CompanionGraphAgent

CFG = {"configurable": {"thread_id": "retry-thread"}}


class _ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls.append(list(messages))
        return self.responses.pop(0)


@tool
def _boom() -> str:
    """总是抛异常的工具（测试用）"""
    raise RuntimeError("boom")


def _call(id_: str = "c0") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "_boom", "args": {}, "id": id_}])


def _tool_messages(result) -> list[ToolMessage]:
    return [m for m in result["messages"] if isinstance(m, ToolMessage)]


class TestStructuredError:
    def test_tool_error_is_structured_json(self):
        llm = _ScriptedLLM([_call("c0"), AIMessage(content="没关系，我们换个办法。")])
        graph = build_main_graph(llm, system_prompt="", tools=[_boom])

        result = graph.invoke(
            {"messages": [HumanMessage(content="试一下")]}, CFG
        )

        tool_msgs = _tool_messages(result)
        assert len(tool_msgs) == 1
        data = json.loads(tool_msgs[0].content)
        assert data["error_type"] == "RuntimeError"
        assert data["retryable"] is True
        assert "boom" in data["message"]


class TestRetryLimit:
    def test_retry_bounded_to_max(self):
        """模型一直重试：失败工具最多执行 3 次（首次 + 2 次重试）"""
        llm = _ScriptedLLM([_call(f"c{i}") for i in range(5)])
        graph = build_main_graph(llm, system_prompt="", tools=[_boom])

        result = graph.invoke(
            {"messages": [HumanMessage(content="试一下")]}, CFG
        )

        assert len(_tool_messages(result)) == 3
        assert len(llm.calls) == 4
        # 第 4 次模型仍返回工具调用 → 被强制丢弃，转兜底说明
        assert result["messages"][-1].content.startswith("我试了几次好像都没能成功")

    def test_model_reply_used_after_limit(self):
        """超限后不再绑定工具；模型按提示给出人格化说明时直接采用"""
        llm = _ScriptedLLM([
            _call("c0"),
            _call("c1"),
            _call("c2"),
            AIMessage(content="抱歉，这个我暂时没能查到，要不再换个方式试试？"),
        ])
        graph = build_main_graph(llm, system_prompt="", tools=[_boom])

        result = graph.invoke(
            {"messages": [HumanMessage(content="试一下")]}, CFG
        )

        assert len(_tool_messages(result)) == 3
        assert result["messages"][-1].content.startswith("抱歉，这个我暂时没能查到")

    def test_hint_injected_when_over_limit(self):
        """超限后上下文应包含“不要再调用工具”的约束"""
        llm = _ScriptedLLM([
            _call("c0"), _call("c1"), _call("c2"),
            AIMessage(content="暂时没能完成，要不再试试？"),
        ])
        graph = build_main_graph(llm, system_prompt="", tools=[_boom])
        graph.invoke({"messages": [HumanMessage(content="试一下")]}, CFG)

        last_call_messages = llm.calls[-1]
        assert any(
            "不要再调用" in str(getattr(m, "content", "")) for m in last_call_messages
        )


class TestErrorNotPersisted:
    def test_tool_error_not_written_to_history(self, tmp_path):
        llm = _ScriptedLLM([_call("c0"), AIMessage(content="没找到相关的，要不再看看？")])
        graph = build_main_graph(llm, system_prompt="", tools=[_boom])
        history_file = tmp_path / "history.json"
        agent = CompanionGraphAgent(graph=graph, history_file=str(history_file))

        result = agent.chat("试一下")

        assert result["reply"].startswith("没找到相关的")
        raw = history_file.read_text(encoding="utf-8")
        assert "retryable" not in raw
        assert "error_type" not in raw
        assert "Traceback" not in raw
