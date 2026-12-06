'''L0 召回格式化与上下文注入：标签 / 截断 / 预算裁剪 / 人格守护'''
from langchain_core.messages import HumanMessage, SystemMessage

from backend.agent.context.builder import build_context, build_segments
from backend.agent.context.budget import Segment, trim_to_budget
from backend.agent.memory.retrieve import (
    RECALL_MAX_CHARS,
    TRUNCATION_MARK,
    format_hit,
    format_hits,
)
from backend.agent.memory.vector_store import VectorHit


def _hit(text: str) -> VectorHit:
    return VectorHit(session_id="s1", turn_index=1, role="human", text=text, score=0.8)


def test_format_hit_has_scope_label():
    line = format_hit(_hit("我想去大理看海"))
    assert line.startswith("[Scope: history]")
    assert "大理" in line


def test_format_hit_truncates_long_text():
    line = format_hit(_hit("很长的回忆" * 100))
    assert line.endswith(TRUNCATION_MARK)
    assert len(line) <= len("[Scope: history] ") + RECALL_MAX_CHARS + len(TRUNCATION_MARK)


def test_format_hits_empty_returns_empty_list():
    assert format_hits([]) == []
    assert format_hits(None) == []


def test_build_context_injects_recall_as_system_message():
    state = {
        "messages": [HumanMessage(content="后来怎么样了？")],
        "recall_context": ["[Scope: history] 你之前说想去大理看海"],
    }
    messages = build_context(state, system_prompt="你是哈达莉。")
    texts = [m.content for m in messages if isinstance(m, SystemMessage)]
    joined = "\n".join(texts)
    assert "你是哈达莉。" in joined
    assert "[Scope: history]" in joined
    assert "大理" in joined


def test_build_segments_recall_kind():
    state = {"messages": [], "recall_context": ["[Scope: history] 片段"]}
    segments = build_segments(state, system_prompt="人格")
    kinds = [segment.kind for segment in segments]
    assert "recall" in kinds


def test_trim_drops_recall_but_keeps_persona():
    segments = [
        Segment("system", "人格设定" * 50, "persona", pinned=True),
        Segment("system", "[Scope: history] " + "久远回忆" * 200, "recall"),
        Segment("system", "关系状态摘要\n细节" * 50, "relation"),
    ]
    kept, record = trim_to_budget(segments, budget=120)
    kinds = [segment.kind for segment in kept]
    assert "persona" in kinds
    assert "recall" not in kinds
    assert record["dropped_recall"] == 1
