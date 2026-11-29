'''L2 结构化事实库：本地可持久化 Store

设计（对应架构 §3.2）：
- namespace 两级：外层按 ``user_id`` 隔离，内层固定三类
  ``user_profile / relationship / tool_preference``；
- 遗忘感知：同 ``(namespace, key)`` 以新值覆盖旧值，旧值保留
  ``superseded_at`` 并可追溯，``version`` 单调递增；
- 同值重复写入做去重（不提升版本），避免多轮重复提炼膨胀；
- 落盘到 JSON（默认 ``chat_history/facts.json``，已被 ``.gitignore`` 覆盖，
  含用户隐私禁止入库），文件损坏时降级为空库、不阻断对话。
'''
from __future__ import annotations

import json
import os
from datetime import datetime

from utils.logger_handler import logger

# 内层三类事实命名空间（顺序即渲染顺序）
NAMESPACES = ("user_profile", "relationship", "tool_preference")
# 单机桌宠默认只有一个用户；外层命名空间预留给多用户扩展
DEFAULT_USER_ID = "default"


def _now() -> str:
    '''当前时间（秒级 ISO 字符串，便于落盘与人工排查）'''
    return datetime.now().isoformat(timespec="seconds")


class FactStore:
    '''结构化事实库：get / put / list / supersede + JSON 持久化

    数据结构：
        {user_id: {namespace: {key: [record, ...]}}}
    ``record`` 为一条事实版本，列表按写入顺序追加，最后一个 active 记录为当前值。
    '''

    def __init__(self, file_path: str | None = None):
        self.file_path = file_path
        self._data: dict[str, dict[str, dict[str, list[dict]]]] = {}
        self._load()

    # ---- 持久化 ----
    def _load(self) -> None:
        '''从文件加载；不存在/为空/损坏时保持空库'''
        if not self.file_path or not os.path.exists(self.file_path):
            return
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                raw = f.read().strip()
            if not raw:
                return
            data = json.loads(raw)
            if isinstance(data, dict):
                self._data = data
        except Exception as e:
            logger.error(f"[FactStore]事实文件损坏或解析失败：{str(e)}，已重置为空")
            self._data = {}

    def save(self) -> None:
        '''把当前事实库写入 JSON 文件（无持久化路径时静默跳过）'''
        if not self.file_path:
            return
        try:
            os.makedirs(os.path.dirname(self.file_path) or ".", exist_ok=True)
            with open(self.file_path, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"[FactStore]事实文件写入失败：{str(e)}")

    # ---- 读写 ----
    def _user_bucket(self, user_id: str) -> dict[str, dict[str, list[dict]]]:
        return self._data.setdefault(user_id, {})

    def get(self, namespace: str, key: str, user_id: str = DEFAULT_USER_ID) -> dict | None:
        '''返回当前生效（未被覆盖）的记录；不存在返回 None'''
        records = self._user_bucket(user_id).get(namespace, {}).get(key, [])
        for record in reversed(records):
            if not record.get("superseded_at"):
                return record
        return None

    def put(self, namespace: str, key: str, value, source_turn=None,
            user_id: str = DEFAULT_USER_ID, confidence: float = 1.0,
            source: str = "rule") -> dict:
        '''写入一条事实：同值去重、异值覆盖旧版本并提升 version'''
        if namespace not in NAMESPACES:
            raise ValueError(f"未知 namespace：{namespace!r}")
        bucket = self._user_bucket(user_id).setdefault(namespace, {})
        records = bucket.setdefault(key, [])
        current = self.get(namespace, key, user_id)

        if current is not None and str(current.get("value")) == str(value):
            # 去重：值未变化，不产生新版本
            return current

        version = (records[-1]["version"] + 1) if records else 1
        if current is not None:
            current["superseded_at"] = _now()
        record = {
            "namespace": namespace,
            "key": key,
            "value": value,
            "confidence": confidence,
            "source": source,
            "version": version,
            "updated_at": _now(),
            "superseded_at": None,
            "source_turn": source_turn,
        }
        records.append(record)
        self.save()
        return record

    def supersede(self, namespace: str, key: str, user_id: str = DEFAULT_USER_ID) -> dict | None:
        '''显式让当前事实失效（不删除，保留历史）'''
        current = self.get(namespace, key, user_id)
        if current is None:
            return None
        current["superseded_at"] = _now()
        self.save()
        return current

    def list(self, namespace: str | None = None, user_id: str = DEFAULT_USER_ID,
             include_superseded: bool = False) -> list[dict]:
        '''列出一条/全部 namespace 的记录；默认只返回 active'''
        bucket = self._user_bucket(user_id)
        namespaces = [namespace] if namespace else list(NAMESPACES)
        result: list[dict] = []
        for ns in namespaces:
            for records in bucket.get(ns, {}).values():
                for record in records:
                    if include_superseded or not record.get("superseded_at"):
                        result.append(record)
        return result

    def load_profile(self, user_id: str = DEFAULT_USER_ID) -> dict[str, list[dict]]:
        '''按 namespace 分组返回当前生效的事实（供上下文装配与评测断言）'''
        grouped: dict[str, list[dict]] = {}
        for ns in NAMESPACES:
            records = self.list(ns, user_id)
            if records:
                grouped[ns] = sorted(records, key=lambda r: r["key"])
        return grouped
