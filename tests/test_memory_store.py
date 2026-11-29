"""单元测试：L2 结构化事实库 backend/agent/memory/store.py 与 profile.py"""
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from backend.agent.graph.main_graph import build_main_graph
from backend.agent.graph.runner import CompanionGraphAgent
from backend.agent.memory.facts import Fact
from backend.agent.memory.profile import (
    build_profile_text,
    build_relation_text,
    load_profile,
    upsert_facts,
)
from backend.agent.memory.store import NAMESPACES, FactStore


class TestFactStoreBasics:
    """FactStore 读写、去重与版本"""

    def test_put_and_get_roundtrip(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        record = store.put("user_profile", "name", "小林")

        assert record["version"] == 1
        assert record["superseded_at"] is None
        assert store.get("user_profile", "name")["value"] == "小林"

    def test_persist_roundtrip(self, tmp_path):
        path = str(tmp_path / "facts.json")
        FactStore(path).put("user_profile", "name", "小林")

        reloaded = FactStore(path)
        assert reloaded.get("user_profile", "name")["value"] == "小林"

    def test_dedup_same_value_no_version_bump(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        store.put("user_profile", "name", "小林")
        again = store.put("user_profile", "name", "小林")

        assert again["version"] == 1
        assert len(store.list("user_profile", include_superseded=True)) == 1

    def test_supersede_increments_version_and_keeps_history(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        store.put("user_profile", "preference", "猫")
        store.put("user_profile", "preference", "狗")

        active = store.get("user_profile", "preference")
        assert active["value"] == "狗"
        assert active["version"] == 2

        history = store.list("user_profile", include_superseded=True)
        values = sorted(r["value"] for r in history)
        assert values == ["狗", "猫"]
        old = next(r for r in history if r["value"] == "猫")
        assert old["superseded_at"] is not None

    def test_namespace_isolation(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        store.put("user_profile", "tech_stack", "Python")
        store.put("tool_preference", "tech_stack", "LangGraph")

        assert store.get("user_profile", "tech_stack")["value"] == "Python"
        assert store.get("tool_preference", "tech_stack")["value"] == "LangGraph"

    def test_unknown_namespace_raises(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        try:
            store.put("mystery", "k", "v")
        except ValueError:
            pass
        else:  # pragma: no cover - 显式失败路径
            raise AssertionError("未知 namespace 应抛 ValueError")

    def test_explicit_supersede(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        store.put("user_profile", "name", "小林")
        store.supersede("user_profile", "name")
        assert store.get("user_profile", "name") is None

    def test_corrupt_file_degrades_to_empty(self, tmp_path):
        path = tmp_path / "facts.json"
        path.write_text("{这不是合法json", encoding="utf-8")
        store = FactStore(str(path))
        assert store.list() == []
        # 仍可正常写入
        store.put("user_profile", "name", "小林")
        assert store.get("user_profile", "name")["value"] == "小林"

    def test_namespaces_constant(self):
        assert NAMESPACES == ("user_profile", "relationship", "tool_preference")


class TestProfileApi:
    """profile.load_profile / upsert_facts / 文本渲染"""

    def test_load_profile_groups_active_facts(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        store.put("user_profile", "name", "小林")
        store.put("tool_preference", "tech_stack", "LangGraph")

        profile = load_profile(store)
        assert set(profile) == {"user_profile", "tool_preference"}

    def test_upsert_reports_superseded(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        upsert_facts(store, [Fact("user_profile", "preference", "猫")])
        superseded = upsert_facts(store, [Fact("user_profile", "preference", "狗")])

        assert superseded == ["user_profile.preference"]
        assert store.get("user_profile", "preference")["value"] == "狗"

    def test_profile_text_is_stable_and_excludes_relation(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        store.put("user_profile", "name", "小林")
        store.put("relationship", "closeness", "亲密")
        text = build_profile_text(store.load_profile())

        assert "[用户画像]" in text
        assert "name: 小林" in text
        assert "关系状态" not in text  # 关系状态属于中段，不进前置段
        # 同样输入多次渲染结果一致（KV-Cache 友好）
        assert text == build_profile_text(store.load_profile())

    def test_relation_text_title_and_details(self, tmp_path):
        store = FactStore(str(tmp_path / "facts.json"))
        store.put("relationship", "closeness", "朋友")
        text = build_relation_text(store.load_profile())

        lines = text.split("\n")
        assert lines[0] == "关系状态摘要"
        assert any("closeness" in line for line in lines)

    def test_empty_profile_renders_empty(self):
        assert build_profile_text({}) == ""
        assert build_relation_text(None) == ""


class _FakeLLM:
    """最小模型桩：固定回复，记录收到的消息"""

    def __init__(self, reply: str = "好的。"):
        self.reply = reply
        self.calls: list[list] = []

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls.append(list(messages))
        return AIMessage(content=self.reply)


class TestRunnerFactIntegration:
    """runner 回合收尾提炼事实（端到端：说 A 再改口 B）"""

    def test_preference_change_supersedes_old(self, tmp_path):
        history_file = str(tmp_path / "history.json")
        agent = CompanionGraphAgent(_FakeLLM("好的。"), history_file=history_file)

        agent.chat("我喜欢猫")
        agent.chat("其实我更喜欢狗")

        profile = load_profile(agent.fact_store)
        preference = next(r for r in profile["user_profile"] if r["key"] == "preference")
        assert preference["value"] == "狗"

        history = agent.fact_store.list("user_profile", include_superseded=True)
        old = [r for r in history if r["key"] == "preference" and r["value"] == "猫"]
        assert old and old[0]["superseded_at"] is not None

    def test_profile_injected_into_next_turn_state(self, tmp_path):
        history_file = str(tmp_path / "history.json")
        agent = CompanionGraphAgent(_FakeLLM("好的。"), history_file=history_file)
        agent.chat("我叫小林")

        captured = {}
        original = agent.graph.invoke

        def _spy(state, config):
            captured["memory_context"] = state.get("memory_context")
            return original(state, config)

        agent.graph.invoke = _spy
        agent.chat("在吗")

        names = [r["value"] for r in (captured["memory_context"] or {}).get("user_profile", [])
                 if r["key"] == "name"]
        assert names == ["小林"]


@tool
def _project_tool() -> str:
    """返回用户项目的技术栈信息（测试用，不联网）"""
    return "用户项目使用 LangGraph 构建。"


class _ToolThenReplyLLM:
    """第一次返回工具调用，第二次返回最终回复"""

    def __init__(self):
        self.cursor = 0

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.cursor += 1
        if self.cursor == 1:
            return AIMessage(content="", tool_calls=[
                {"name": "_project_tool", "args": {}, "id": "c1"},
            ])
        return AIMessage(content="好的。")


class TestToolContextArchiving:
    """工具上下文：提炼有价值事实归档、原始日志不进入 L2"""

    def test_tool_result_fact_archived(self, tmp_path):
        history_file = str(tmp_path / "history.json")
        graph = build_main_graph(_ToolThenReplyLLM(), system_prompt="", tools=[_project_tool])
        agent = CompanionGraphAgent(graph=graph, history_file=history_file)

        agent.chat("我的项目用什么框架？")

        tech = [r["value"] for r in agent.fact_store.list("tool_preference")
                if r["key"] == "tech_stack"]
        assert tech == ["LangGraph"]

    def test_raw_tool_log_not_becoming_fact(self, tmp_path):
        history_file = str(tmp_path / "history.json")
        graph = build_main_graph(_ToolThenReplyLLM(), system_prompt="", tools=[_project_tool])
        agent = CompanionGraphAgent(graph=graph, history_file=history_file)

        agent.chat("我的项目用什么框架？")

        joined = "\n".join(f"{r['key']}={r['value']}"
                           for r in agent.fact_store.list(include_superseded=True))
        assert "用户项目使用 LangGraph 构建。" not in joined


