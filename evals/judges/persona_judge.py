'''人格漂移评分器骨架（阶段二）

本模块只登记评分接口与 rubric 加载，不接入默认评测：
- 真实评分需要模型与 API Key，由 ``judge`` marker 门控，默认跳过；
- 评分实现留到阶段二收口，阶段三再固化权重与门控。
'''
from pathlib import Path

RUBRIC_PATH = Path(__file__).resolve().parent / "persona_rubric.md"


def load_rubric() -> str:
    '''读取 5 分制人格一致性 rubric 文本'''
    return RUBRIC_PATH.read_text(encoding="utf-8")


def build_judge_prompt(reply: str, persona: str = "", memory: str = "") -> str:
    '''拼装评分提示词（供阶段二接入 LLM 评分器使用）'''
    rubric = load_rubric()
    return (
        f"{rubric}\n\n"
        f"# 待评分回复\n{reply}\n\n"
        f"# 人格设定\n{persona}\n\n"
        f"# 记忆画像\n{memory}\n"
    )
