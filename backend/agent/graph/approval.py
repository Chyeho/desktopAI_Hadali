'''敏感工具 HITL 审批节点

仅当本轮模型请求的工具命中敏感名单（`SENSITIVE_TOOLS` 精确名或 `SENSITIVE_TOOL_PREFIXES`
服务前缀，如 windows-mcp 整组）时才挂起图（`interrupt`），普通工具直接透传，保持默认对话零感知；
审批走独立通道，不复用客户端 Esc 的 `/v1/interrupt`（后者是传输层取消，见执行文档 D1）。

恢复流程：
    result = graph.invoke(state, config)          # 命中敏感工具 → 返回 __interrupt__
    graph.invoke(Command(resume={...}), config)   # approved / modified_args 后从断点继续

设计要点（D8）：节点本身无副作用，恢复时重跑也不会重放已完成的工具；「已完成的
工具不重放」由 checkpoint 中已有的 ToolMessage 保证，因此用时序上的副作用计数即可断言。
'''
import json
from typing import Any
from uuid import uuid4

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.types import interrupt

# 敏感工具白名单：命中才需要用户确认（精确工具名）。
SENSITIVE_TOOLS: set[str] = set()

# 敏感服务前缀：该 MCP 服务的全部工具一律需要确认。
# MCP 工具在 graph 内带服务名前缀（tool_name_prefix=True，如 windows-mcp_Launch-Tool），
# 因此 windows-mcp（电脑操作：点击 / 输入 / 启动程序等）整组纳入 HITL，无需逐个枚举。
SENSITIVE_TOOL_PREFIXES: tuple[str, ...] = ("windows-mcp_",)

# 拒绝执行时回传给模型的工具结果文本（保持历史合法：每个 tool_call 都要有 ToolMessage）
REJECTED_TOOL_RESULT = "用户取消了这次操作，未执行工具。"

# 审批挂起时向用户展示的默认说明
DEFAULT_APPROVAL_REASON = "该工具属于敏感操作，需要你确认后才能执行。"


def _last_message(messages: list[BaseMessage]) -> BaseMessage | None:
    return messages[-1] if messages else None


def _pending_tool_calls(messages: list[BaseMessage]) -> list[dict]:
    '''取最后一条 AI 消息上的工具调用（approval 紧跟在 agent 之后执行）'''
    last = _last_message(messages)
    if isinstance(last, AIMessage):
        return list(last.tool_calls or [])
    return []


def is_sensitive_tool(name: str) -> bool:
    '''工具是否需要人工审批：精确白名单或命中敏感服务前缀'''
    if not name:
        return False
    if name in SENSITIVE_TOOLS:
        return True
    return any(name.startswith(prefix) for prefix in SENSITIVE_TOOL_PREFIXES)


def _sensitive_calls(tool_calls: list[dict]) -> list[dict]:
    return [call for call in tool_calls if is_sensitive_tool(call.get("name"))]


def _ensure_message_id(message: AIMessage) -> None:
    '''为缺少 id 的 AI 消息补一个 id：恢复后按 id 原位替换改参消息'''
    if not message.id:
        try:
            message.id = f"approval-{uuid4().hex}"
        except Exception:  # 个别 pydantic 配置不可变时兜底忽略
            pass


def _rejected_messages(tool_calls: list[dict]) -> list[ToolMessage]:
    '''拒绝执行时，为每个待执行调用补一条错误 ToolMessage，保持历史合法'''
    rejected: list[ToolMessage] = []
    for index, call in enumerate(tool_calls):
        rejected.append(
            ToolMessage(
                content=REJECTED_TOOL_RESULT,
                tool_call_id=call.get("id") or f"rejected-{index}",
                name=call.get("name"),
                status="error",
            )
        )
    return rejected


def _apply_modified_args(message: AIMessage, target_name: str,
                         modified_args: dict) -> AIMessage:
    '''把审批修改后的参数写回目标工具调用，返回同 id 的新消息（add_messages 原位替换）'''
    new_calls: list[dict] = []
    applied = False
    for call in message.tool_calls:
        call = dict(call)
        if not applied and call.get("name") == target_name:
            merged = dict(call.get("args") or {})
            merged.update(modified_args or {})
            call["args"] = merged
            applied = True
        new_calls.append(call)
    return AIMessage(
        content=message.content,
        tool_calls=new_calls,
        additional_kwargs=dict(message.additional_kwargs),
        id=message.id,
    )


def _parse_decision(payload: Any) -> dict:
    '''解析 resume 载荷：允许 dict 或 JSON 字符串'''
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, str) and payload.strip():
        try:
            parsed = json.loads(payload)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def approval_node(state: dict) -> dict:
    '''审批节点：命中敏感工具时挂起，恢复后按批准 / 改参 / 拒绝继续'''
    messages: list[BaseMessage] = list(state.get("messages") or [])
    tool_calls = _pending_tool_calls(messages)
    sensitive = _sensitive_calls(tool_calls)
    if not sensitive:
        # 未命中白名单：直接透传，保持原拓扑行为等价（D2）
        return {"approval_decision": "tools"}

    last = _last_message(messages)
    assert isinstance(last, AIMessage)
    _ensure_message_id(last)

    first = sensitive[0]
    payload = {
        "tool": first.get("name"),
        "args": first.get("args") or {},
        "reason": DEFAULT_APPROVAL_REASON,
        "calls": [
            {"id": call.get("id"), "name": call.get("name"), "args": call.get("args") or {}}
            for call in tool_calls
        ],
    }
    decision = _parse_decision(interrupt(payload))

    if not decision.get("approved"):
        return {
            "messages": _rejected_messages(tool_calls),
            "approval_decision": "agent",
        }

    modified_args = decision.get("modified_args") or decision.get("args")
    if isinstance(modified_args, dict) and modified_args:
        updated = _apply_modified_args(last, first.get("name"), modified_args)
        return {"messages": [updated], "approval_decision": "tools"}

    return {"approval_decision": "tools"}


def route_after_approval(state: dict) -> str:
    '''审批后的条件边：批准 → tools；拒绝 → 回到 agent 生成人格化说明'''
    return state.get("approval_decision") or "tools"
