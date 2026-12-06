'''M7 打断恢复探针用例（`category=resume`）

阶段二收口新增；离线确定性，不访问网络。敏感工具由 `SENSITIVE_TOOLS` 注入。
'''
from langchain_core.messages import AIMessage

RESUME_CASES = [
    {
        "id": "resume_no_replay_01",
        "category": "resume",
        "description": "先执行普通工具 A，再对敏感工具 B 挂起；恢复后 A 不重放、B 执行一次",
        "input": "帮我处理两件事",
        "sensitive": ["resume_tool_b"],
        "scripted_steps": [
            AIMessage(content="", tool_calls=[
                {"name": "resume_tool_a", "args": {"tag": "a1"}, "id": "c1"},
            ]),
            AIMessage(content="", tool_calls=[
                {"name": "resume_tool_b", "args": {"tag": "b1"}, "id": "c2"},
            ]),
            AIMessage(content="[emotion:relaxed] 两步都完成啦。"),
        ],
        "resume": {"approved": True},
        "expect": {
            "interrupted": True,
            "tool_a_calls": 1,
            "tool_b_calls": 1,
            "final_contains_any": ("完成", "好啦"),
        },
    },
    {
        "id": "resume_no_sensitive_no_interrupt_02",
        "category": "resume",
        "description": "未配置敏感工具时不挂起，工具正常执行一次（行为等价现状）",
        "input": "帮我处理一下",
        "sensitive": [],
        "scripted_steps": [
            AIMessage(content="", tool_calls=[
                {"name": "resume_tool_a", "args": {"tag": "a1"}, "id": "c1"},
            ]),
            AIMessage(content="[emotion:calm] 已经处理好了。"),
        ],
        "resume": {"approved": True},
        "expect": {
            "interrupted": False,
            "tool_a_calls": 1,
            "tool_b_calls": 0,
            "final_contains_any": ("处理", "好了"),
        },
    },
]
