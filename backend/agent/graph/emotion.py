'''情绪标签解析与流式过滤

图引擎的输出约定：
    [emotion:happy]
    今天也想陪用户聊聊天呀。

- 标签只出现在开头，解析后从正文剥离；
- 非法/缺失回退 neutral（沿用 agent/expression_driver.py 的标签集合）；
- 流式场景下标签可能跨 token，EmotionStreamFilter 负责缓冲并剥离。
'''
import re

from backend.agent.expression_driver import VALID_EMOTIONS, validate_emotion

# 标签前允许的包装符：空白、反引号、引号、Markdown 强调符等（模型常把示例格式一起抄回来）
_LEAD_WRAP = r"[\s`'\"“”‘’*_~•·\-]*"
# 标签后只吞掉空白、反引号和 Markdown 符号；引号可能是正文本身的开头（如“你好呀”），不能误吞
_TRAIL_WRAP = r"[\s`*_~•·\-]*"
# 规范情绪标签：[emotion:happy] / [emotion=happy] / ［emotion：happy］ / `[emotion:happy]`
# 标签值允许任意非闭合符（含中文占位“标签”），非法值由 validate_emotion 回退 neutral；
# 但无论如何都要把标签从正文中剥离，避免泄漏到用户可见回复。
EMOTION_TAG_RE = re.compile(
    rf"^{_LEAD_WRAP}[\[［【]\s*emotion\s*[:：=]\s*([^\]］】\n]{{1,24}}?)\s*[\]］】]{_TRAIL_WRAP}",
    re.IGNORECASE,
)
# 裸情绪标签：[happy] / ［sad］ / （shy）：模型常省略 "emotion:" 前缀。
# 只匹配合法情绪词，避免误伤 [笑哭] 这类普通方括号文本。
_BARE_TAG_RE = re.compile(
    rf"^{_LEAD_WRAP}[\[［【（]\s*({'|'.join(sorted(VALID_EMOTIONS, key=len, reverse=True))})\s*[\]］】）]{_TRAIL_WRAP}",
    re.IGNORECASE,
)
# 流式缓冲上限：超过仍未闭合的 '[' 视为普通文本，避免卡住输出
MAX_TAG_BUFFER = 64
# 流式阶段允许出现在标签前的包装符（与 _LEAD_WRAP 保持一致）
_WRAP_CHARS = set("`'\"“”‘’*_~•·- ")
_OPEN_CHARS = set("[［【（")
_CLOSE_CHARS = set("]］】）")


def _match_emotion_tag(content: str) -> tuple[re.Match | None, str]:
    '''匹配开头的情绪标签，返回 (match, emotion)

    先匹配规范的 ``[emotion:xxx]``，再回退到模型简写的 ``[xxx]``；
    规范形式即使值非法也剥离并回退 neutral，裸标签只认合法情绪词。
    '''
    match = EMOTION_TAG_RE.match(content)
    if match:
        raw = match.group(1).strip().strip("`'\"“”‘’*_~•·- ").lower()
        return match, validate_emotion(raw)
    match = _BARE_TAG_RE.match(content)
    if match:
        return match, validate_emotion(match.group(1).lower())
    return None, "neutral"


def parse_emotion_tag(content: str) -> tuple[str, str]:
    '''解析开头情绪标签，返回 (emotion, 正文)

    即使标签值非法（如模型原样输出“标签”或全角标点），也会剥离标签，
    只把 emotion 回退为 neutral，绝不让标签出现在用户可见正文里。
    '''
    if not content:
        return "neutral", ""
    match, emotion = _match_emotion_tag(content)
    if match is None:
        return "neutral", content
    return emotion, content[match.end():]


class EmotionStreamFilter:
    '''流式情绪标签过滤器

    用法：
        filter_ = EmotionStreamFilter()
        for token in tokens:
            text = filter_.feed(token)
            if text:
                yield text
        tail = filter_.flush()

    只处理回复开头的标签；一旦确认不是标签，后续 token 原样透传。
    '''

    def __init__(self) -> None:
        self._buffer = ""
        self._started = False
        # 标签刚被剥离时，紧随其后的换行/空格不应展示给用户
        self._after_tag = False

    def feed(self, token: str) -> str:
        '''喂入一个 token，返回可立即展示的干净文本（可能为空串）'''
        if not token:
            return ""
        if self._started:
            if self._after_tag:
                token = token.lstrip(" \t\r\n")
                if not token:
                    return ""
                self._after_tag = False
            return token

        self._buffer += token
        # 跳过标签可能带的包装符（反引号、引号、Markdown 强调符、空白等）
        idx = 0
        while idx < len(self._buffer) and self._buffer[idx] in _WRAP_CHARS:
            idx += 1
        if idx >= len(self._buffer):
            # 目前只有包装符，无法判断，继续缓冲
            return ""
        if self._buffer[idx] not in _OPEN_CHARS:
            # 首个有效字符不是左括号 → 不是标签，原样透传
            self._started = True
            text = self._buffer
            self._buffer = ""
            return text

        # 以左括号开头：可能是尚未闭合的情绪标签，先缓冲到闭合符
        has_close = any(ch in _CLOSE_CHARS for ch in self._buffer[idx + 1:])
        if not has_close and len(self._buffer) < MAX_TAG_BUFFER:
            return ""
        match, _ = _match_emotion_tag(self._buffer)
        self._started = True
        if match:
            self._after_tag = True
            rest = self._buffer[match.end():]
            self._buffer = ""
            return rest
        # 括号开头但不是情绪标签（如 [笑哭]）→ 普通文本
        text = self._buffer
        self._buffer = ""
        return text

    def flush(self) -> str:
        '''结束流式输出，返回缓冲区剩余文本'''
        if self._started or not self._buffer:
            self._buffer = ""
            return ""
        text = self._buffer
        self._buffer = ""
        self._started = True
        return text
