'''L0 向量库：LanceDB 本地持久化 + 本地哈希 embedding（无网络）

设计（对应执行文档 T1 / 决策 D1、D2）：
- 回合收尾把 human / ai 文本写入本地 LanceDB，索引目录默认随历史文件目录
  （``chat_history/vector_index``，已被 ``.gitignore`` 覆盖），也可用
  ``VECTOR_INDEX_PATH`` 覆盖；
- 检索融合「向量相似度 + 词面重叠」，缓解人名 / 事件名等专有名词漏召回；
- 不依赖远程 embedding：使用本地确定性哈希 embedding，默认运行无网络；
- LanceDB 缺失、索引损坏时优雅降级为空召回，不阻断对话。
'''
from __future__ import annotations

import hashlib
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterable

from utils.logger_handler import logger
from utils.time_utils import strip_time_markers, strip_user_time

try:  # 可选依赖：缺失时整库降级
    import lancedb
    _LANCE_AVAILABLE = True
except Exception:  # pragma: no cover - 依赖缺失环境
    lancedb = None
    _LANCE_AVAILABLE = False

try:
    import pyarrow as pa
except Exception:  # pragma: no cover - lancedb 正常安装时一定存在
    pa = None

# 本地 embedding 维度与检索默认参数
DEFAULT_EMBED_DIM = 256
DEFAULT_TOP_K = 4
# 融合分数阈值：低于该值视为不相关，空召回时不注入任何内容（D2）
DEFAULT_THRESHOLD = 0.2
# 向量相似度 / 词面重叠的融合权重
VECTOR_WEIGHT = 0.6
LEXICAL_WEIGHT = 0.4
# 索引目录环境变量；默认由 runner 按历史文件目录推导
VECTOR_INDEX_ENV = "VECTOR_INDEX_PATH"
# 默认表名（单表多会话，检索时按 session_id 过滤）
TABLE_NAME = "turns"

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
_EMOTION_TAG_RE = re.compile(r"\[emotion:[^\]]*\]", re.IGNORECASE)


def _text_grams(text: str) -> list[str]:
    '''把文本切成检索用 token：英文/数字整词 + 中文相邻二字组合

    中文用 bigram 而不是单字，避免「我 / 你 / 的」等高频单字制造大量假重叠。
    '''
    tokens = _TOKEN_RE.findall((text or "").lower())
    grams: list[str] = []
    for index, token in enumerate(tokens):
        grams.append(token)
        if "\u4e00" <= token <= "\u9fff" and index + 1 < len(tokens):
            nxt = tokens[index + 1]
            if "\u4e00" <= nxt <= "\u9fff":
                grams.append(token + nxt)
    return grams


def _hash_index(token: str, dim: int) -> tuple[int, float]:
    '''确定性哈希：token → (维度下标, ±1 符号)'''
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    return value % dim, (1.0 if value & 1 else -1.0)


class HashingEmbedder:
    '''本地确定性哈希 embedding（无模型、无网络、跨进程稳定）'''

    def __init__(self, dim: int = DEFAULT_EMBED_DIM):
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        '''词袋哈希 + 符号哈希 + L2 归一化，输出定长稠密向量'''
        vector = [0.0] * self.dim
        for token in _text_grams(text):
            index, sign = _hash_index(token, self.dim)
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm <= 0:
            return vector
        return [value / norm for value in vector]


@dataclass
class VectorHit:
    '''一条召回结果（带来源元数据，便于溯源与测试断言）'''

    session_id: str
    turn_index: int
    role: str
    text: str
    score: float = 0.0
    ts: int = 0


def _clean_text(content: str, role: str) -> str:
    '''剥离时间标记 / 用户时间前缀 / 情绪标签，只留可检索正文'''
    text = strip_time_markers(content or "")
    if role == "human":
        text = strip_user_time(text)
    else:
        text = _EMOTION_TAG_RE.sub("", text)
    return " ".join(text.split())


def _escape_sql(value: str) -> str:
    '''转义 SQL where 字符串中的单引号（session_id 已在上游校验）'''
    return value.replace("'", "''")


class VectorStore:
    '''LanceDB 本地向量库封装：add_turn / search / persist

    线程安全：主图在 worker 线程内执行，写入与检索都串行化。
    '''

    def __init__(self, path: str | None = None, dim: int = DEFAULT_EMBED_DIM,
                 table_name: str = TABLE_NAME):
        self.path = path or os.getenv(VECTOR_INDEX_ENV) or ""
        self.dim = dim
        self.table_name = table_name
        self.embedder = HashingEmbedder(dim)
        self._db = None
        self._lock = threading.RLock()
        self._warned = False
        self._available = _LANCE_AVAILABLE and bool(self.path)
        if self._available:
            self._connect()

    @property
    def available(self) -> bool:
        '''LanceDB 与索引路径是否可用'''
        return self._available

    def _degrade(self, reason: str) -> None:
        '''降级：只告警一次，不抛异常'''
        self._available = False
        if not self._warned:
            self._warned = True
            logger.warning(f"[VectorStore]向量检索降级为空召回：{reason}")

    def _connect(self):
        '''建立/复用 LanceDB 连接；失败时降级'''
        if self._db is not None:
            return self._db
        try:
            os.makedirs(self.path, exist_ok=True)
            self._db = lancedb.connect(self.path)
        except Exception as exc:
            self._degrade(str(exc))
        return self._db

    def _schema(self):
        return pa.schema([
            pa.field("id", pa.string()),
            pa.field("session_id", pa.string()),
            pa.field("turn_index", pa.int64()),
            pa.field("role", pa.string()),
            pa.field("text", pa.string()),
            pa.field("ts", pa.int64()),
            pa.field("vector", pa.list_(pa.float32(), self.dim)),
        ])

    def _open_table(self):
        '''打开已有表；不存在返回 None'''
        db = self._connect()
        if db is None:
            return None
        try:
            return db.open_table(self.table_name)
        except Exception:
            return None

    def add_turn(self, session_id: str, turn_index: int,
                 messages: Iterable[Any]) -> int:
        '''把一个回合内的 human / ai 消息写入索引，返回实际写入条数

        工具 / 系统消息不入库（工具日志属任务级临时作用域，见技术文档 §6.2.1）。
        '''
        if not self._available or not session_id:
            return 0
        records: list[dict] = []
        now_ms = int(time.time() * 1000)
        for message in messages:
            role = "human" if getattr(message, "type", "") == "human" else (
                "ai" if getattr(message, "type", "") == "ai" else ""
            )
            if not role:
                continue
            raw = getattr(message, "content", "")
            text = _clean_text(raw if isinstance(raw, str) else str(raw), role)
            if len(text) < 2:
                continue
            record_id = hashlib.blake2b(
                f"{session_id}:{turn_index}:{role}:{text}".encode("utf-8"),
                digest_size=12,
            ).hexdigest()
            records.append({
                "id": record_id,
                "session_id": session_id,
                "turn_index": int(turn_index),
                "role": role,
                "text": text,
                "ts": now_ms,
                "vector": self.embedder.embed(text),
            })
        if not records:
            return 0
        with self._lock:
            try:
                table = self._open_table()
                if table is None:
                    db = self._connect()
                    if db is None:
                        return 0
                    table = db.create_table(self.table_name, schema=self._schema())
                table.add(records)
            except Exception as exc:
                self._degrade(f"写入失败：{exc}")
                return 0
        return len(records)

    def _lexical_score(self, query_grams: set[str], text: str) -> float:
        '''词面重叠得分：query bigram 被文档覆盖的比例'''
        if not query_grams:
            return 0.0
        doc_grams = set(_text_grams(text))
        if not doc_grams:
            return 0.0
        overlap = len(query_grams & doc_grams)
        return min(1.0, overlap / len(query_grams))

    def search(self, query: str, top_k: int = DEFAULT_TOP_K,
               threshold: float = DEFAULT_THRESHOLD,
               session_id: str | None = None) -> list[VectorHit]:
        '''检索召回片段；空查询 / 空索引 / 索引损坏均返回空列表'''
        if not self._available or not (query or "").strip():
            return []
        with self._lock:
            table = self._open_table()
            if table is None:
                return []
            try:
                builder = table.search(self.embedder.embed(query)).limit(max(top_k * 4, top_k))
                if session_id:
                    builder = builder.where(
                        f"session_id = '{_escape_sql(session_id)}'", prefilter=True
                    )
                rows = builder.to_list()
            except Exception as exc:
                self._degrade(f"检索失败：{exc}")
                return []

        query_grams = set(_text_grams(query))
        hits: list[VectorHit] = []
        for row in rows:
            text = str(row.get("text") or "")
            distance = float(row.get("_distance", 1.0))
            # 向量已 L2 归一化：L2² = 2 - 2cos，故 cosine = 1 - distance / 2
            cosine = max(0.0, min(1.0, 1.0 - distance / 2.0))
            score = VECTOR_WEIGHT * cosine + LEXICAL_WEIGHT * self._lexical_score(query_grams, text)
            if score < threshold:
                continue
            hits.append(VectorHit(
                session_id=str(row.get("session_id") or ""),
                turn_index=int(row.get("turn_index") or 0),
                role=str(row.get("role") or ""),
                text=text,
                score=round(score, 4),
                ts=int(row.get("ts") or 0),
            ))
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:top_k]

    def count(self) -> int:
        '''当前索引条数（调试 / 测试用）'''
        if not self._available:
            return 0
        with self._lock:
            table = self._open_table()
            if table is None:
                return 0
            try:
                return int(table.count_rows())
            except Exception:
                return 0
