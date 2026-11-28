"""单元测试：规则版事实提取器 backend/agent/memory/facts.py"""
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from backend.agent.memory.facts import FactExtractor


def _facts(messages):
    return FactExtractor().extract(messages)


def _values(facts, namespace, key):
    return [f.value for f in facts if f.namespace == namespace and f.key == key]


class TestExtractFromHuman:
    """HumanMessage 文本规则"""

    def test_extract_name(self):
        facts = _facts([HumanMessage(content="[2026-11-28 10:00] 我叫小林")])
        assert _values(facts, "user_profile", "name") == ["小林"]

    def test_extract_preference_then_change(self):
        messages = [HumanMessage(content="我喜欢猫"), HumanMessage(content="其实我更喜欢狗")]
        facts = _facts(messages)
        prefs = _values(facts, "user_profile", "preference")
        # 提取阶段保留顺序，覆盖语义由 FactStore 处理
        assert prefs[-1] == "狗"

    def test_question_not_treated_as_fact(self):
        facts = _facts([HumanMessage(content="我叫什么名字？"), HumanMessage(content="我喜欢什么动物？")])
        assert _values(facts, "user_profile", "name") == []
        assert _values(facts, "user_profile", "preference") == []

    def test_extract_birthday(self):
        facts = _facts([HumanMessage(content="我的生日是 3 月 14 日")])
        assert _values(facts, "user_profile", "important_date") == ["3月14日"]

    def test_extract_tech_stack_when_user_states(self):
        facts = _facts([HumanMessage(content="我的项目用 LangGraph 写的")])
        assert _values(facts, "tool_preference", "tech_stack") == ["LangGraph"]

    def test_tech_mention_without_use_verb_ignored(self):
        facts = _facts([HumanMessage(content="LangGraph 是什么？")])
        assert _values(facts, "tool_preference", "tech_stack") == []

    def test_ai_message_not_extracted(self):
        facts = _facts([AIMessage(content="你叫小林，喜欢猫")])
        assert facts == []


class TestExtractFromTool:
    """ToolMessage 结果只保留有价值事实，丢弃技术噪声"""

    def test_tool_result_tech_fact(self):
        message = ToolMessage(content="用户项目使用 LangGraph 构建。", tool_call_id="t1", name="web_search")
        facts = _facts([message])
        assert _values(facts, "tool_preference", "tech_stack") == ["LangGraph"]

    def test_tool_error_status_skipped(self):
        message = ToolMessage(content="LangGraph boom", tool_call_id="t1",
                              name="web_search", status="error")
        assert _facts([message]) == []

    def test_tool_noise_traceback_skipped(self):
        message = ToolMessage(
            content="Traceback ... FileNotFoundError: C:\\secret\\config.json LangGraph",
            tool_call_id="t1", name="read_file",
        )
        assert _facts([message]) == []


class TestDedupAndThreshold:
    """去重与置信度阈值"""

    def test_same_fact_deduplicated(self):
        facts = _facts([HumanMessage(content="我叫小林"), HumanMessage(content="我叫小林")])
        assert _values(facts, "user_profile", "name") == ["小林"]

    def test_low_confidence_filtered(self):
        extractor = FactExtractor(min_confidence=0.95)
        facts = extractor.extract([HumanMessage(content="我的项目用 LangGraph 写的")])
        # tech_stack 置信度 0.7 < 0.95，应被过滤
        assert _values(facts, "tool_preference", "tech_stack") == []
