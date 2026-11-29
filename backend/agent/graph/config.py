'''陪伴主图的模型生成参数

原先复用 legacy 情感模式的 `MODE_REGISTRY["emotion"]["model_params"]`，
抽出后主图不再依赖 `agent/mode_configs`，便于旧多模式代码整体归档。
'''

# 与 legacy 情感陪伴模式保持一致的生成参数（温度偏高，回复更自然有变化）
GRAPH_MODEL_PARAMS = {
    "temperature": 0.7,
    "max_tokens": 1024,
    "top_p": 0.9,
    "presence_penalty": 0.5,
    "frequency_penalty": 0.3,
}

# 工具自愈重试上限：首次调用 + 最多 2 次重试；超限后不再发起工具调用
MAX_TOOL_RETRIES = 2

# 重试超限时注入的对话内约束（只在本轮上下文生效，不写 state / 镜像）
TOOL_RETRY_EXHAUSTED_HINT = (
    "工具已经连续失败多次，请不要再调用任何工具；"
    "请用符合人格的温柔语气向用户说明暂时没能完成，并建议换一种方式。"
)

# 模型无视“不提供工具”的极端情况下的兜底回复（含人格化失败解释词）
TOOL_RETRY_EXHAUSTED_REPLY = (
    "[emotion:worried]\n我试了几次好像都没能成功，要不我们换个方式试试？"
)
