'''上下文预算：Token 估算、分段配额与按优先级裁剪

对应架构 §4「预算动态分配」与决策 D6：
- 人格段固定小比例、**永不裁剪**；
- 超预算裁剪顺序：L0 召回片段 → 工具结果 → 旧对话 → 关系摘要细节；
- 关系摘要**标题**永不裁剪，只裁其后的细节行。
'''
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# 粗略总预算（token）：中文近似「1 字 1 token」，按字节长度/2 估算已留余量
TOTAL_TOKEN_BUDGET = 6000
# 陪伴对话历史占比（架构要求 50–60%）
DIALOG_RATIO = 0.55
# 人格与画像底座是否固定（不可裁剪）
PROFILE_FIXED = True
# 单条工具结果注入上限（token）
TOOL_RESULT_MAX_TOKENS = 200


def estimate_tokens(text: str) -> int:
    '''粗略估算文本 token 数（中文/英文混合按字符数/2，至少为 1）'''
    text = text or ""
    return max(1, math.ceil(len(text) / 2))


@dataclass
class Segment:
    '''装配段：既承载消息文本，也承载裁剪所需元信息'''

    role: str               # system / human / ai / tool
    content: str
    kind: str               # persona / relation / dialog / tool
    pinned: bool = False    # 永不裁剪（人格段、关系摘要标题）
    message: Any = None     # 原始 BaseMessage（对话段复用，保留 id/类型）

    def tokens(self) -> int:
        return estimate_tokens(self.content)


def total_tokens(segments: list[Segment]) -> int:
    return sum(segment.tokens() for segment in segments)


def _trim_relation(segment: Segment) -> bool:
    '''把关系摘要裁剪为仅保留首行标题；发生裁剪返回 True'''
    lines = segment.content.split("\n")
    if len(lines) <= 1:
        return False
    segment.content = lines[0]
    return True


def trim_to_budget(segments: list[Segment],
                   budget: int = TOTAL_TOKEN_BUDGET) -> tuple[list[Segment], dict]:
    '''按 D6 顺序裁剪并返回 (保留段, 裁剪记录)'''
    kept = list(segments)
    record = {
        "before_tokens": total_tokens(segments),
        "after_tokens": 0,
        "dropped_recall": 0,
        "dropped_tools": 0,
        "dropped_dialogs": 0,
        "trimmed_relation": False,
    }

    def over_budget() -> int:
        return total_tokens(kept) - budget

    # 阶段零：L0 召回片段（背景信息，优先让位于当前对话与工具结果）
    if over_budget() > 0:
        for segment in [s for s in kept if s.kind == "recall" and not s.pinned]:
            if over_budget() <= 0:
                break
            kept.remove(segment)
            record["dropped_recall"] += 1

    # 阶段一：工具结果（从旧到新）
    if over_budget() > 0:
        for segment in [s for s in kept if s.kind == "tool" and not s.pinned]:
            if over_budget() <= 0:
                break
            kept.remove(segment)
            record["dropped_tools"] += 1

    # 阶段二：旧对话（从旧到新），保留最后一条与最后一条用户消息
    if over_budget() > 0:
        dialogs = [s for s in kept if s.kind == "dialog" and not s.pinned]
        protect = set()
        if dialogs:
            protect.add(id(dialogs[-1]))
        humans = [s for s in dialogs if s.role == "human"]
        if humans:
            protect.add(id(humans[-1]))
        for segment in dialogs:
            if over_budget() <= 0:
                break
            if id(segment) in protect:
                continue
            kept.remove(segment)
            record["dropped_dialogs"] += 1

    # 阶段三：关系摘要细节（保留标题行）
    if over_budget() > 0:
        for segment in [s for s in kept if s.kind == "relation"]:
            if over_budget() <= 0:
                break
            if _trim_relation(segment):
                record["trimmed_relation"] = True

    record["after_tokens"] = total_tokens(kept)
    return kept, record
