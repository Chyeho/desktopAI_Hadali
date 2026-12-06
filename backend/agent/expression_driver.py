'''情感标签校验（core 层）

core 只负责校验大模型输出的情感标签是否合法；
"情感 → live2d 动作组" 的映射与实际播放属于表现层，位于 client/emotion_map.py。
'''
from utils.logger_handler import logger

# 支持的情感标签集合（与系统提示词中约定保持一致）
VALID_EMOTIONS = {
    "happy",      # 开心（Flick + 笑眼）
    "sad",        # 难过（Flick@Body + 低垂眉眼）
    "angry",      # 生气（Tap@Body + 皱眉撇嘴）
    "surprised",  # 惊讶（Tap + 睁大眼张嘴）
    "neutral",    # 平静（保持常态）
    "shy",        # 害羞（FlickDown + 脸红）
    "worried",    # 担心（FlickDown + 垂眉）
    "excited",    # 兴奋（Tap + 睁大眼张嘴）
    "thinking",   # 思考（Idle + 眼球上移）
    "relaxed",    # 放松（Flick + 笑眼）
}


def validate_emotion(emotion: str) -> str:
    '''校验情感标签，非法标签回退为 neutral'''
    if emotion not in VALID_EMOTIONS:
        logger.warning(f"[expression_driver]收到未知情感标签：{emotion}，回退为 neutral")
        return "neutral"
    return emotion
