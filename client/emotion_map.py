'''情感驱动（client 表现层）：根据情感标签驱动 live2d 形象播放对应动作

表情资源为 hiyori 模型自带的动作组，映射如下（neutral 保持常态）：
    thinking  → Idle        了解并思考
    relaxed   → Flick       悠闲/摇头晃脑
    happy     → Flick       开心
    shy       → FlickDown   害羞
    worried   → FlickDown   担心
    surprised → Tap         惊讶
    excited   → Tap         兴奋
    angry     → Tap@Body    生气
    sad       → Flick@Body  难过
    neutral   ：无动作，保持常态（自动呼吸/眨眼）

动作组本身的幅度偏小，Live2DWidget 会额外叠加 MOTION_POSE_MAP 中的面部参数
（嘴型/眉毛/脸颊/眯眼），让表情在动作结束后仍然清晰可辨；随后平滑过渡回常态。

跨线程：driver 可能在 AIWorker 子线程被调用，通过 widget 的 request_play_motion
信号（QueuedConnection）把动作播放请求转发到主线程执行，避免子线程操作 OpenGL。

本模块只依赖 Live2DWidget 的信号，不 import Qt，也不 import agent；
情感标签的合法性校验由 core 层（agent/expression_driver.py）负责。
'''
from utils.logger_handler import logger

# 情感标签 → hiyori 动作组映射（neutral 未列出，表示保持常态）
EMOTION_MOTION_MAP = {
    "thinking": "Idle",
    "relaxed": "Flick",
    "happy": "Flick",
    "shy": "FlickDown",
    "worried": "FlickDown",
    "surprised": "Tap",
    "excited": "Tap",
    "angry": "Tap@Body",
    "sad": "Flick@Body",
}

# 动作组 → 面部参数覆盖（在 model.Update() 之后写入，弥补自带动作面部变化不明显）
MOTION_POSE_MAP = {
    # 开心/放松：笑眼 + 嘴角上扬 + 脸红
    "Flick": {
        "ParamMouthForm": 1.0,
        "ParamEyeLSmile": 1.0,
        "ParamEyeRSmile": 1.0,
        "ParamCheek": 0.6,
    },
    # 害羞/担心：脸红 + 眼睛半闭 + 眉毛微垂
    "FlickDown": {
        "ParamCheek": 1.0,
        "ParamEyeLOpen": 0.55,
        "ParamEyeROpen": 0.55,
        "ParamBrowLForm": 0.5,
        "ParamBrowRForm": 0.5,
        "ParamMouthForm": 0.5,
    },
    # 惊讶/兴奋：睁大眼 + 张嘴 + 眉毛上扬
    "Tap": {
        "ParamEyeLOpen": 1.0,
        "ParamEyeROpen": 1.0,
        "ParamMouthOpenY": 0.7,
        "ParamBrowLForm": 0.7,
        "ParamBrowRForm": 0.7,
    },
    # 生气：眉头下压 + 嘴角下撇
    "Tap@Body": {
        "ParamBrowLForm": -1.0,
        "ParamBrowRForm": -1.0,
        "ParamMouthForm": -0.9,
        "ParamEyeLOpen": 0.8,
        "ParamEyeROpen": 0.8,
    },
    # 难过：眉眼低垂 + 嘴角下撇
    "Flick@Body": {
        "ParamBrowLForm": -0.5,
        "ParamBrowRForm": -0.5,
        "ParamEyeLOpen": 0.6,
        "ParamEyeROpen": 0.6,
        "ParamMouthForm": -0.8,
    },
    # 思考：眼球上移 + 微皱眉
    "Idle": {
        "ParamEyeBallY": 0.5,
        "ParamBrowLForm": 0.3,
        "ParamBrowRForm": 0.3,
        "ParamMouthForm": 0.2,
    },
}



def drive_expression(emotion: str, live2d_widget=None) -> None:
    '''根据情感标签驱动 live2d 形象表情动画

    参数：
        emotion        : 大模型输出的情感标签
        live2d_widget  : Live2DWidget 实例（提供 request_play_motion 信号，
                         跨线程安全地请求主线程播放动作）；为空（如纯命令行测试）时仅记录日志
    '''
    logger.info(f"[emotion_map]触发表情：{emotion}")

    if live2d_widget is None:
        return

    group = EMOTION_MOTION_MAP.get(emotion)
    if group is None:
        # 无对应动作：保持常态（自动呼吸/眨眼），无需播放
        return

    try:
        # 通过信号跨线程请求主线程播放动作（避免子线程操作 OpenGL）
        live2d_widget.request_play_motion.emit(group)
    except Exception as e:
        logger.warning(f"[emotion_map]表情驱动失败：{e}")
