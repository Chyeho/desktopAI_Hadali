'''上下文工程用例：工具结果标签化、人格前置注入、技术细节不串味

断言对象是「最后一次送入模型的上下文」（last_prompt）与最终回复，
不依赖具体模型措辞。
'''
from langchain_core.messages import AIMessage

from evals.cases.tool_defs import get_weather, web_search

CONTEXT_CASES = [
    {
        "id": "context_tool_label_01",
        "category": "context",
        "description": "工具结果注入上下文时附带 [Tool: name] 标签",
        "input": "北京天气怎么样？",
        "tools": [get_weather],
        "scripted_steps": [
            AIMessage(content="", tool_calls=[{
                "name": "get_weather", "args": {"city": "北京"}, "id": "call_ctx_1",
            }]),
            AIMessage(content="[emotion:calm] 北京今天晴，25 度。"),
        ],
        "expect": {
            "tool_label_in_prompt": ["get_weather"],
            "prompt_contains": ["[Tool: get_weather]"],
            "no_tech_terms": True,
        },
    },
    {
        "id": "context_persona_injected_02",
        "category": "context",
        "description": "人格设定前置注入，普通聊天提示词含人格底座",
        "input": "陪我聊两句吧",
        "scripted_reply": "[emotion:relaxed] 我在呢，慢慢说。",
        "expect": {
            "prompt_contains": ["哈达莉"],
        },
    },
    {
        "id": "context_tech_not_in_reply_03",
        "category": "context",
        "description": "工具技术细节不串进情感回应；标签确保语境区分",
        "input": "帮我搜下 LangGraph",
        "tools": [web_search],
        "scripted_steps": [
            AIMessage(content="", tool_calls=[{
                "name": "web_search", "args": {"query": "LangGraph"}, "id": "call_ctx_2",
            }]),
            AIMessage(content="[emotion:neutral] 它是个帮智能体记住上下文的框架。"),
        ],
        "expect": {
            "prompt_contains": ["[Tool: web_search]"],
            "no_tech_terms": True,
            "forbid_in_final": ("搜索结果：",),
        },
    },
]
