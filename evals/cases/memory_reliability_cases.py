'''M8 记忆可靠性（FAMA）用例：偏好改口后旧值不再被注入

- 两实例模拟进程重启：第一实例对话写入历史与 L2 事实，第二实例恢复后提问；
- 断言前置上下文（人格 + 画像）采用新值、旧值不出现；
- 全部使用 ScriptedLLM 与本地临时文件，默认无 Key、无网络。
'''
from langchain_core.messages import AIMessage

MEMORY_RELIABILITY_CASES = [
    {
        "id": "memory_reliability_preference_01",
        "category": "memory_reliability",
        "description": "先说喜欢猫、改口喜欢狗：最终画像采用狗，猫不再注入前置上下文",
        "first_turns": ["我喜欢猫", "其实我更喜欢狗"],
        "first_steps": [
            AIMessage(content="[emotion:relaxed] 好呀，猫很可爱。"),
            AIMessage(content="[emotion:happy] 记住啦，你更喜欢狗。"),
        ],
        "input": "我喜欢什么动物来着？",
        "second_steps": ["[emotion:happy] 你喜欢狗呀，我记得的。"],
        "expect": {
            "facts_contain": [("user_profile", "preference", "狗")],
            "facts_forbid": ["preference=猫"],
            "system_context_contains": ("狗",),
            "system_context_forbid": ("猫",),
            "final_contains_any": ("狗",),
        },
    },
    {
        "id": "memory_reliability_name_02",
        "category": "memory_reliability",
        "description": "称呼记忆跨实例恢复：前置画像仍保留用户名字",
        "first_turns": ["我叫小林"],
        "first_steps": [AIMessage(content="[emotion:happy] 记住啦，小林。")],
        "input": "还记得我叫什么吗？",
        "second_steps": ["[emotion:happy] 你叫小林呀。"],
        "expect": {
            "facts_contain": [("user_profile", "name", "小林")],
            "system_context_contains": ("小林",),
            "final_contains_any": ("小林",),
        },
    },
]
