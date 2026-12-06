"""单元测试：环境状态注入（T4-B / D14）

覆盖：tts_status=down / mcp_status=loading 命中提示词约束；状态不写入 JSON 镜像。
"""
from langchain_core.messages import AIMessage, HumanMessage

from backend.agent.context.builder import build_context, build_env_text
from backend.agent.graph.main_graph import build_main_graph
from backend.agent.graph.runner import CompanionGraphAgent


class _CaptureLLM:
    def __init__(self):
        self.messages = []

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.messages = list(messages)
        return AIMessage(content="我在呢。")


class TestEnvText:
    def test_tts_down_constraint(self):
        text = build_env_text({"tts_status": "down"})
        assert "语音" in text and "文字" in text

    def test_mcp_loading_constraint(self):
        text = build_env_text({"mcp_status": {"demo": "loading"}})
        assert "demo" in text and "加载" in text

    def test_no_constraint_when_healthy(self):
        assert build_env_text({"tts_status": "ready", "mcp_status": {}}) == ""

    def test_build_context_includes_env(self):
        messages = build_context({"messages": [HumanMessage(content="你好")],
                                  "tts_status": "down"})
        joined = "\n".join(str(getattr(m, "content", "")) for m in messages)
        assert "语音" in joined


class TestEnvInjection:
    def test_tts_status_reaches_prompt(self, tmp_path):
        llm = _CaptureLLM()
        graph = build_main_graph(llm, system_prompt="你是哈达莉。")
        agent = CompanionGraphAgent(graph=graph, history_file=str(tmp_path / "h.json"))

        agent.chat("你好", tts_status="down")

        joined = "\n".join(str(getattr(m, "content", "")) for m in llm.messages)
        assert "语音" in joined

    def test_env_status_not_written_to_history(self, tmp_path):
        llm = _CaptureLLM()
        graph = build_main_graph(llm, system_prompt="你是哈达莉。")
        history_file = tmp_path / "h.json"
        agent = CompanionGraphAgent(graph=graph, history_file=str(history_file))

        agent.chat("你好", tts_status="down")

        raw = history_file.read_text(encoding="utf-8")
        assert "tts_status" not in raw
        assert "mcp_status" not in raw
