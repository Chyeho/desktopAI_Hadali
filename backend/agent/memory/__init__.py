'''分层记忆：L2 结构化事实库 + L0 本地向量回查

- store        : L2 本地可持久化 Store（namespace 两级、遗忘感知）
- facts        : 规则版事实提取器（纯函数、无网络）
- profile      : 面向主图的读写 API 与稳定文本渲染
- vector_store : L0 LanceDB 本地向量库（哈希 embedding、混合检索、可降级）
- retrieve     : L0 召回片段格式化（``[Scope: history]`` 标签 + 截断）
'''
from backend.agent.memory.store import DEFAULT_USER_ID, NAMESPACES, FactStore
from backend.agent.memory.facts import Fact, FactExtractor
from backend.agent.memory.profile import (
    build_profile_text,
    build_relation_text,
    load_profile,
    upsert_facts,
)
from backend.agent.memory.vector_store import HashingEmbedder, VectorHit, VectorStore
from backend.agent.memory.retrieve import format_hit, format_hits

__all__ = [
    "FactStore",
    "Fact",
    "FactExtractor",
    "NAMESPACES",
    "DEFAULT_USER_ID",
    "load_profile",
    "upsert_facts",
    "build_profile_text",
    "build_relation_text",
    "VectorStore",
    "VectorHit",
    "HashingEmbedder",
    "format_hit",
    "format_hits",
]
