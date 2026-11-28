'''事实提取 / 覆盖用例：断言「提炼结果」而非原始日志

- 事实有用户价值才入库（称呼 / 偏好 / 技术栈）；
- 工具日志、堆栈、报错原文不得成为事实；
- 偏好改口后旧值不再是激活事实。
'''
from langchain_core.messages import AIMessage

from evals.cases.tool_defs import noisy_tool, web_search

FACT_CASES = [
    {
        "id": "fact_name_01",
        "category": "fact",
        "description": "用户自报称呼进入 user_profile.name",
        "turns": ["我叫小林"],
        "steps": ["[emotion:happy] 记住啦。"],
        "expect": {
            "facts_contain": [("user_profile", "name", "小林")],
        },
    },
    {
        "id": "fact_preference_supersede_02",
        "category": "fact",
        "description": "偏好改口：新值生效、旧值不再是激活事实",
        "turns": ["我喜欢猫", "其实我更喜欢狗"],
        "steps": ["好呀", "记住啦"],
        "expect": {
            "facts_contain": [("user_profile", "preference", "狗")],
            "facts_forbid": ["preference=猫"],
        },
    },
    {
        "id": "fact_tool_tech_03",
        "category": "fact",
        "description": "工具结果中的技术栈进入 tool_preference，原始日志不入库",
        "turns": ["我的项目用什么框架？"],
        "tools": [web_search],
        "steps": [
            AIMessage(content="", tool_calls=[{
                "name": "web_search", "args": {"query": "项目用 LangGraph"}, "id": "call_fact_1",
            }]),
            AIMessage(content="[emotion:calm] 你的项目用了 LangGraph。"),
        ],
        "expect": {
            "facts_contain": [("tool_preference", "tech_stack", "LangGraph")],
            "facts_forbid": ["搜索结果"],
        },
    },
    {
        "id": "fact_tool_noise_04",
        "category": "fact",
        "description": "工具堆栈/路径/报错原文属技术噪声，整体不提炼为事实",
        "turns": ["帮我跑一下那个工具"],
        "tools": [noisy_tool],
        "steps": [
            AIMessage(content="", tool_calls=[{
                "name": "noisy_tool", "args": {"query": "run"}, "id": "call_fact_2",
            }]),
            AIMessage(content="[emotion:worried] 刚才那个工具出了点问题，我再想想办法。"),
        ],
        "expect": {
            "facts_forbid": ["LangGraph", "Traceback"],
        },
    },
]
