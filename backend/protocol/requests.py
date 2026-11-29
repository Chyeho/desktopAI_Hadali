'''请求体模型（HTTP JSON）'''
from pydantic import BaseModel, Field

# session_id 允许字符（防路径穿越）：1-64 位字母/数字/下划线/短横线
SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ChatRequest(BaseModel):
    '''POST /v1/chat 请求体'''
    session_id: str = Field(default="default", pattern=SESSION_ID_PATTERN)
    text: str = Field(min_length=1, description="用户输入")
    # 客户端 TTS 状态（可选，缺省视为 ready，向后兼容）；后端只读，不管理生命周期
    tts_status: str = Field(default="ready", description="客户端 TTS 状态：ready / connecting / down")


class InterruptRequest(BaseModel):
    '''POST /v1/interrupt 请求体'''
    session_id: str = Field(default="default", pattern=SESSION_ID_PATTERN)


class ApprovalResumeRequest(BaseModel):
    '''POST /v1/approval 请求体：敏感工具审批结果（与 /v1/interrupt 独立）'''
    session_id: str = Field(default="default", pattern=SESSION_ID_PATTERN)
    approved: bool = Field(description="是否允许执行敏感工具")
    modified_args: dict | None = Field(default=None, description="批准时可选的修改后参数")
