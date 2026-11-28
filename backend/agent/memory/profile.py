'''面向主图的 L2 读写 API 与稳定文本渲染

- ``load_profile`` / ``upsert_facts``：主图与 runner 的入口；
- ``build_profile_text``：前置段（人格 + 画像），跨轮稳定、KV-Cache 友好；
- ``build_relation_text``：中段关系状态摘要，首行为标题（裁剪时保留）。
'''
from backend.agent.memory.facts import Fact
from backend.agent.memory.store import DEFAULT_USER_ID, FactStore

# namespace → 中文标题（渲染与裁剪时复用）
NAMESPACE_TITLES = {
    "user_profile": "用户画像",
    "relationship": "关系状态摘要",
    "tool_preference": "工具偏好",
}
# 前置段包含的命名空间（关系状态单独放中段）
FRONT_NAMESPACES = ("user_profile", "tool_preference")


def load_profile(store: FactStore, user_id: str = DEFAULT_USER_ID) -> dict[str, list[dict]]:
    '''读取当前生效的画像，按 namespace 分组'''
    return store.load_profile(user_id)


def upsert_facts(store: FactStore, facts: list[Fact], source_turn=None,
                 user_id: str = DEFAULT_USER_ID) -> list[str]:
    '''写入事实并返回被覆盖的 ``namespace.key`` 列表（供评测断言遗忘感知）'''
    superseded: list[str] = []
    for fact in facts:
        before = store.get(fact.namespace, fact.key, user_id)
        store.put(
            fact.namespace,
            fact.key,
            fact.value,
            source_turn=source_turn,
            user_id=user_id,
            confidence=fact.confidence,
            source=fact.source,
        )
        if before is not None and str(before.get("value")) != str(fact.value):
            superseded.append(f"{fact.namespace}.{fact.key}")
    return superseded


def build_profile_text(profile: dict[str, list[dict]] | None) -> str:
    '''渲染前置段文本：用户画像 + 工具偏好（顺序固定，内容稳定）'''
    if not profile:
        return ""
    lines: list[str] = []
    for ns in FRONT_NAMESPACES:
        records = profile.get(ns) or []
        if not records:
            continue
        lines.append(f"[{NAMESPACE_TITLES[ns]}]")
        for record in sorted(records, key=lambda r: r["key"]):
            lines.append(f"- {record['key']}: {record['value']}")
    return "\n".join(lines)


def build_relation_text(profile: dict[str, list[dict]] | None) -> str:
    '''渲染关系状态摘要：首行为标题，其余为细节（超预算时可裁剪细节）'''
    if not profile:
        return ""
    records = profile.get("relationship") or []
    if not records:
        return ""
    lines = [NAMESPACE_TITLES["relationship"]]
    for record in sorted(records, key=lambda r: r["key"]):
        lines.append(f"- {record['key']}: {record['value']}")
    return "\n".join(lines)
