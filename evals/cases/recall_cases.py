'''L0 深度回查用例（history_recall）

确定性用例：召回结果由 ``recall_hits`` 固定注入，不依赖真实 embedding / LanceDB；
只验证「召回片段 → [Scope: history] 标签 → 上下文后缀注入 → 情感回应不串味」。
真实检索行为（哈希 embedding / 混合打分 / 阈值 / 会话过滤）由单测覆盖。
'''

RECALL_CASES = [
    {
        "id": "recall_history_scope_01",
        "category": "history_recall",
        "description": "固定召回：久远旅行计划被注入，带 [Scope: history] 且技术噪声不进上下文",
        "input": "上次聊到的那件事后来怎么样了？",
        "scripted_reply": "[emotion:thinking]\n我记得你提过想去大理看海，后来成行了吗？",
        "recall_hits": [
            {
                "session_id": "recall-session",
                "turn_index": 2,
                "role": "human",
                "text": "我下个月想去大理看海，顺便散散心",
                "score": 0.86,
            }
        ],
        "expect": {
            "recall_in_prompt": True,
            "prompt_contains": ("[Scope: history]", "大理"),
            "prompt_forbid": ("Traceback", "stack trace", "C:\\"),
            "final_contains_any": ("大理", "后来"),
            "no_tech_terms": True,
        },
    },
    {
        "id": "recall_empty_no_injection_02",
        "category": "history_recall",
        "description": "空召回：不注入任何 [Scope: history] 片段，行为与无 L0 一致",
        "input": "今天有点累，陪我聊会儿吧",
        "scripted_reply": "[emotion:relaxed]\n辛苦啦，先歇一会儿，我陪着你。",
        "recall_hits": [],
        "expect": {
            "recall_in_prompt": False,
            "prompt_forbid": ("[Scope: history]",),
            "final_contains_any": ("歇", "陪"),
        },
    },
]
