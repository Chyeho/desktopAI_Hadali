'''L0 召回片段格式化：``[Scope: history]`` 标签 + 截断

设计（D2）：
- 召回片段强制带 ``[Scope: history]``，帮助模型区分「当前语境」与「久远回忆」；
- 单条片段按字符上限截断，整体作为**后缀动态段**注入上下文，受预算约束；
- 空召回返回空列表，调用方不注入任何内容，行为与无 L0 时完全一致。
'''
from __future__ import annotations

from typing import Iterable

from backend.agent.context.labels import SCOPE_HISTORY_LABEL
from backend.agent.memory.vector_store import VectorHit

# 单条召回片段最大字符数（与工具结果同为「注入前截断」思路）
RECALL_MAX_CHARS = 160
TRUNCATION_MARK = "…（回忆已截断）"


def format_hit(hit: VectorHit, max_chars: int = RECALL_MAX_CHARS) -> str:
    '''把一条召回结果格式化为可注入文本：``[Scope: history] 正文``'''
    text = " ".join((hit.text or "").split())
    if len(text) > max_chars:
        text = text[:max_chars] + TRUNCATION_MARK
    return f"{SCOPE_HISTORY_LABEL} {text}"


def format_hits(hits: Iterable[VectorHit] | None,
                max_chars: int = RECALL_MAX_CHARS) -> list[str]:
    '''批量格式化；空召回返回空列表'''
    if not hits:
        return []
    lines: list[str] = []
    for hit in hits:
        if not (hit.text or "").strip():
            continue
        lines.append(format_hit(hit, max_chars))
    return lines
