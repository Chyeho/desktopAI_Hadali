'''L0 向量库：哈希 embedding / 写入 / 检索 / 会话过滤 / 降级'''
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from backend.agent.memory import vector_store as vs_module
from backend.agent.memory.vector_store import HashingEmbedder, VectorStore


def test_hashing_embedder_deterministic_and_normalized():
    embedder = HashingEmbedder(dim=64)
    first = embedder.embed("大理看海")
    second = embedder.embed("大理看海")
    other = embedder.embed("今天下雨")
    assert first == second
    assert len(first) == 64
    assert pytest.approx(sum(v * v for v in first), rel=1e-6) == 1.0
    assert first != other


def test_add_turn_and_search_hits_relevant(tmp_path):
    store = VectorStore(str(tmp_path / "index"))
    assert store.available
    store.add_turn("s1", 1, [
        HumanMessage(content="我下个月想去大理看海，顺便散散心"),
        AIMessage(content="[emotion:happy]\n大理的海一定很美，记得多拍点照片。"),
        ToolMessage(content="tool raw log", tool_call_id="t1", name="web_search"),
        SystemMessage(content="system prompt"),
    ])
    assert store.count() >= 2

    hits = store.search("大理看海", top_k=3, threshold=0.0, session_id="s1")
    assert hits
    assert any("大理" in hit.text for hit in hits)
    assert all("tool raw log" not in hit.text for hit in hits)
    assert all("[emotion" not in hit.text for hit in hits)


def test_search_filters_by_session(tmp_path):
    store = VectorStore(str(tmp_path / "index"))
    store.add_turn("s1", 1, [HumanMessage(content="我喜欢大理的洱海")])
    store.add_turn("s2", 1, [HumanMessage(content="我下周去成都吃火锅")])

    hits = store.search("大理", threshold=0.0, session_id="s2")
    assert all(hit.session_id == "s2" for hit in hits)
    assert store.search("大理", threshold=0.0, session_id="missing") == []


def test_search_empty_query_and_empty_index(tmp_path):
    store = VectorStore(str(tmp_path / "index"))
    assert store.search("", session_id="s1") == []
    assert store.search("大理", session_id="s1") == []


def test_threshold_filters_all(tmp_path):
    store = VectorStore(str(tmp_path / "index"))
    store.add_turn("s1", 1, [HumanMessage(content="大理看海")])
    assert store.search("大理看海", threshold=1.01, session_id="s1") == []


def test_unavailable_when_lancedb_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(vs_module, "lancedb", None)
    store = VectorStore(str(tmp_path / "index"))
    assert store.available is False
    assert store.add_turn("s1", 1, [HumanMessage(content="大理")]) == 0
    assert store.search("大理", session_id="s1") == []
    assert store.count() == 0


def test_corrupted_index_path_degrades(tmp_path):
    broken = tmp_path / "not_a_dir"
    broken.write_text("x", encoding="utf-8")
    store = VectorStore(str(broken))
    assert store.available is False
    assert store.search("大理") == []


def test_human_time_prefix_and_emotion_stripped(tmp_path):
    store = VectorStore(str(tmp_path / "index"))
    store.add_turn("s1", 1, [
        HumanMessage(content="[2026-12-06 10:00] 我住在杭州"),
        AIMessage(content="[emotion:shy]\n杭州很美呀"),
    ])
    hits = store.search("杭州", threshold=0.0, session_id="s1")
    assert hits
    joined = "\n".join(hit.text for hit in hits)
    assert "2026-12-06" not in joined
    assert "[emotion" not in joined
