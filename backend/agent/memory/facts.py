'''事实提取器：从本轮消息中提炼结构化事实

默认规则版（纯函数、无网络、无 API Key），保证 ``pytest evals/`` 可离线运行：
- 只提取白名单类别（称呼 / 偏好 / 重要日期 / 技术栈）；
- 工具结果只保留「对用户有价值」的事实，路径 / 堆栈 / 报错原文等技术噪声整条丢弃；
- 用 ``confidence`` 阈值过滤低置信候选，疑问句不当作偏好或称呼。

模型提炼可作为可选后端注入，但默认不启用（见 ``FactExtractor(backend=...)``）。
'''
import re
from dataclasses import dataclass
from typing import Callable

from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage

from utils.time_utils import strip_user_time

# 技术栈白名单：命中即视为可能有价值的「工具偏好」事实
TECH_KEYWORDS = (
    "LangGraph",
    "LangChain",
    "FastAPI",
    "PySide6",
    "Python",
    "JavaScript",
    "TypeScript",
    "React",
    "Vue",
    "Django",
    "Rust",
    "Golang",
    "Java",
)

# 技术噪声：命中任一即整条工具结果不提炼（路径、堆栈、异常原文）
TOOL_NOISE = (
    "Traceback",
    "FileNotFoundError",
    "RuntimeError",
    "Exception",
    "Error:",
    "status_code",
    "C:\\",
    "/usr/",
    "/home/",
)

# 称呼类正则（值在后续做疑问词校验）
NAME_PATTERNS = (
    re.compile(r"我叫([\u4e00-\u9fa5A-Za-z0-9]{1,12})"),
    re.compile(r"叫我([\u4e00-\u9fa5A-Za-z0-9]{1,12})"),
    re.compile(r"我的名字(?:是|叫)([\u4e00-\u9fa5A-Za-z0-9]{1,12})"),
)
# 偏好：「我喜欢」「我更喜欢」「我最喜欢」「我还是喜欢」
PREFERENCE_PATTERN = re.compile(r"我(?:更|最|还是)?喜欢([\u4e00-\u9fa5A-Za-z0-9]{1,12})")
# 重要日期：生日 X 月 Y 日
BIRTHDAY_PATTERN = re.compile(r"生日[是为：:\s]*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?")
# 技术栈使用意图：「用 / 使用 / 基于 / 采用 LangGraph」
TECH_USE_PATTERNS = tuple(
    re.compile(r"(?:用|使用|基于|采用)\s*" + re.escape(kw)) for kw in TECH_KEYWORDS
)
# 疑问/指代词：出现在候选值里说明不是陈述性事实
QUESTION_WORDS = ("什么", "谁", "啥", "哪", "吗", "？", "?")
# 无信息量的泛称，避免「叫我一下」被当成称呼
NAME_STOPWORDS = {"一下", "一声", "起来", "过来"}


@dataclass
class Fact:
    '''一条结构化事实候选'''

    namespace: str
    key: str
    value: str
    confidence: float = 0.8
    source: str = "rule"


def _message_text(message: BaseMessage) -> str:
    content = message.content if isinstance(message.content, str) else str(message.content)
    return strip_user_time(content)


def _is_informative(value: str) -> bool:
    '''候选值必须非空、不含疑问/指代词'''
    value = (value or "").strip()
    if not value:
        return False
    return not any(word in value for word in QUESTION_WORDS)


class FactExtractor:
    '''规则版事实提取器（可选模型后端，默认关闭）'''

    def __init__(self, min_confidence: float = 0.6,
                 backend: Callable[[list[BaseMessage]], list[Fact]] | None = None):
        self.min_confidence = min_confidence
        self.backend = backend

    def extract(self, messages: list[BaseMessage], tools=None) -> list[Fact]:
        '''从消息序列提炼事实，去重后返回置信度达标的候选'''
        candidates: list[Fact] = []
        for message in messages:
            if isinstance(message, HumanMessage):
                candidates.extend(self._from_text(_message_text(message)))
            elif isinstance(message, ToolMessage):
                candidates.extend(self._from_tool(message))
        if self.backend is not None:
            try:
                candidates.extend(self.backend(messages) or [])
            except Exception:
                # 模型后端异常不影响规则结果
                pass

        result: list[Fact] = []
        seen: set[tuple[str, str, str]] = set()
        for fact in candidates:
            if fact.confidence < self.min_confidence:
                continue
            signature = (fact.namespace, fact.key, str(fact.value))
            if signature in seen:
                continue
            seen.add(signature)
            result.append(fact)
        return result

    def _from_text(self, text: str) -> list[Fact]:
        facts: list[Fact] = []
        for pattern in NAME_PATTERNS:
            match = pattern.search(text)
            if match:
                value = match.group(1)
                if _is_informative(value) and value not in NAME_STOPWORDS:
                    facts.append(Fact("user_profile", "name", value, confidence=0.9))
                break

        match = PREFERENCE_PATTERN.search(text)
        if match and _is_informative(match.group(1)):
            facts.append(Fact("user_profile", "preference", match.group(1), confidence=0.7))

        match = BIRTHDAY_PATTERN.search(text)
        if match:
            value = f"{int(match.group(1))}月{int(match.group(2))}日"
            facts.append(Fact("user_profile", "important_date", value, confidence=0.85))

        for pattern, keyword in zip(TECH_USE_PATTERNS, TECH_KEYWORDS):
            if pattern.search(text):
                facts.append(Fact("tool_preference", "tech_stack", keyword, confidence=0.7))
                break
        return facts

    def _from_tool(self, message: ToolMessage) -> list[Fact]:
        content = message.content if isinstance(message.content, str) else str(message.content)
        if getattr(message, "status", None) == "error":
            return []
        if any(noise in content for noise in TOOL_NOISE):
            return []
        for keyword in TECH_KEYWORDS:
            if keyword in content:
                return [Fact("tool_preference", "tech_stack", keyword,
                             confidence=0.65, source="tool")]
        return []
