"""单元测试：上下文装配器 backend/agent/context/（budget / labels / builder）"""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from backend.agent.context.budget import (
    Segment,
    estimate_tokens,
    total_tokens,
    trim_to_budget,
)
from backend.agent.context.builder import build_context
from backend.agent.context.labels import (
    SCOPE_HISTORY_LABEL,
    TRUNCATION_MARK,
    label_tool_result,
)


class TestEstimateAndLabels:
    """Token 估算与工具标签"""

    def test_estimate_tokens_positive(self):
        assert estimate_tokens("") == 1
        assert estimate_tokens("你好世界") >= 1

    def test_label_tool_result_format(self):
        text = label_tool_result("get_weather", "晴，25 度")
        assert text.startswith("[Tool: get_weather]\n")
        assert "晴，25 度" in text

    def test_label_truncates_long_content(self):
        text = label_tool_result("web_search", "字" * 1000, max_tokens=10)
        assert TRUNCATION_MARK in text
        assert len(text) < 1000

    def test_scope_history_label_reserved(self):
        assert SCOPE_HISTORY_LABEL == "[Scope: history]"


class TestTrimOrder:
    """超预算裁剪顺序：工具结果 → 旧对话 → 关系摘要细节"""

    def _segments(self):
        return [
            Segment("system", "人格设定", "persona", pinned=True),
            Segment("system", "关系状态摘要\n- closeness: 亲密", "relation"),
            Segment("human", "第一条旧对话" * 10, "dialog"),
            Segment("ai", "第二条旧对话" * 10, "dialog"),
            Segment("human", "最近一条用户消息", "dialog"),
            Segment("tool", "工具结果" * 20, "tool"),
        ]

    def test_persona_never_trimmed(self):
        kept, record = trim_to_budget(self._segments(), budget=1)
        kinds = [s.kind for s in kept]
        assert "persona" in kinds
        assert record["before_tokens"] > record["after_tokens"]

    def test_tool_dropped_before_dialog(self):
        kept, record = trim_to_budget(self._segments(), budget=80)
        # 工具结果应最先被裁掉
        assert record["dropped_tools"] >= 1
        assert not any(s.kind == "tool" for s in kept) or record["dropped_dialogs"] > 0

    def test_relation_title_survives_trim(self):
        kept, record = trim_to_budget(self._segments(), budget=40)
        relation = next(s for s in kept if s.kind == "relation")
        assert relation.content.split("\n")[0] == "关系状态摘要"

    def test_last_user_message_protected(self):
        kept, _ = trim_to_budget(self._segments(), budget=20)
        assert any(s.kind == "dialog" and s.content == "最近一条用户消息" for s in kept)

    def test_under_budget_no_trim(self):
        segments = self._segments()
        kept, record = trim_to_budget(segments, budget=10_000)
        assert total_tokens(kept) == record["before_tokens"]
        assert record["dropped_tools"] == 0 and record["dropped_dialogs"] == 0


class TestBuildContext:
    """三段装配与向后兼容"""

    def test_backward_compatible_without_profile(self):
        state = {"messages": [HumanMessage(content="你好")]}
        messages = build_context(state, system_prompt="测试提示词", profile=None)

        assert isinstance(messages[0], SystemMessage)
        assert messages[0].content == "测试提示词"  # 与旧行为逐字一致
        assert isinstance(messages[1], HumanMessage)

    def test_no_system_prompt_no_profile_keeps_messages(self):
        state = {"messages": [HumanMessage(content="你好")]}
        messages = build_context(state, system_prompt="", profile=None)
        assert [m.type for m in messages] == ["human"]

    def test_front_contains_persona_and_profile(self):
        state = {"messages": [HumanMessage(content="你好")]}
        profile = {"user_profile": [
            {"namespace": "user_profile", "key": "name", "value": "小林", "version": 1},
        ]}
        messages = build_context(state, system_prompt="你是哈达莉", profile=profile)

        front = messages[0]
        assert isinstance(front, SystemMessage)
        assert "你是哈达莉" in front.content
        assert "[用户画像]" in front.content
        assert "name: 小林" in front.content

    def test_relation_is_separate_middle_system_message(self):
        state = {"messages": [HumanMessage(content="你好")]}
        profile = {"relationship": [
            {"namespace": "relationship", "key": "closeness", "value": "亲密", "version": 1},
        ]}
        messages = build_context(state, system_prompt="人格", profile=profile)

        assert isinstance(messages[1], SystemMessage)
        assert messages[1].content.startswith("关系状态摘要")

    def test_front_stable_across_turns(self):
        profile = {"user_profile": [
            {"namespace": "user_profile", "key": "name", "value": "小林", "version": 1},
        ]}
        first = build_context({"messages": [HumanMessage(content="第一轮")]},
                              system_prompt="人格", profile=profile)[0].content
        second = build_context({"messages": [HumanMessage(content="第二轮")]},
                               system_prompt="人格", profile=profile)[0].content
        assert first == second  # 前置段跨轮稳定，KV-Cache 友好

    def test_tool_message_labeled(self):
        state = {"messages": [
            HumanMessage(content="查天气"),
            AIMessage(content="", tool_calls=[{"name": "get_weather", "args": {}, "id": "1"}]),
            ToolMessage(content="晴，25 度", tool_call_id="1", name="get_weather"),
        ]}
        messages = build_context(state, system_prompt="人格", profile=None)
        tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
        assert tool_messages and tool_messages[-1].content.startswith("[Tool: get_weather]")
        assert tool_messages[-1].tool_call_id == "1"
