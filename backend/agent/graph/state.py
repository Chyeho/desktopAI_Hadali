'''陪伴主图的共享状态定义

messages 使用 add_messages reducer：节点返回的新消息会追加到已有列表，
并支持按消息 id 原位更新（后续流式占位/重写场景可直接复用）。
'''
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    '''主图与游戏子图共享的状态'''

    # 对话消息（持续累积）
    messages: Annotated[list[AnyMessage], add_messages]
    # 感知门控结果：chat 走陪伴 agent，game 走游戏子图
    route: str
    # 游戏请求原文（进入游戏子图时使用）
    game_request: str | None
    # 情绪状态占位
    emotion_state: str | None
    # 任务级临时作用域：仅在本轮工具生命周期内有效，回合结束由 runner 清空；
    # 不写入 JSON 历史镜像（HistoryStore 只存 messages），也不进入 L2 原始日志
    task_brief: str | None
    task_scope: dict | None
    # L2 画像快照：每轮由 runner 注入，供上下文装配器消费（不写入 JSON 镜像）
    memory_context: dict | None
    # L0 召回片段（已带 [Scope: history] 标签）：每轮由 runner 检索注入，
    # 只进 state 与提示词，不写入 JSON 镜像
    recall_context: list[str] | None
    # 审批路由结果：tools（批准/透传）或 agent（拒绝后回到 agent 生成说明）
    approval_decision: str | None
    # 环境状态（T4-B）：客户端 TTS 状态（ready/connecting/down），只进 state 与提示词
    tts_status: str | None
    # MCP 服务状态快照（服务名 → idle/loading/ready/error/unavailable），只进 state 与提示词
    mcp_status: dict | None
