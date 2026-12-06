'''工具-陪伴切换自然度评分器骨架（阶段二收口）

与 `persona_judge.py` 共用接口约定：只登记 rubric 加载与提示词拼装，
真实 LLM 评分由 `judge` marker 门控，默认跳过（D7）。
'''
from pathlib import Path

RUBRIC_PATH = Path(__file__).resolve().parent / "switching_rubric.md"


def load_switching_rubric() -> str:
    '''读取 5 分制切换自然度 rubric 文本'''
    return RUBRIC_PATH.read_text(encoding="utf-8")


def build_switching_prompt(reply: str, tool_summary: str = "",
                           persona: str = "") -> str:
    '''拼装评分提示词（供阶段二接入 LLM 评分器使用）'''
    rubric = load_switching_rubric()
    return (
        f"{rubric}\n\n"
        f"# 待评分回复\n{reply}\n\n"
        f"# 工具任务摘要\n{tool_summary}\n\n"
        f"# 人格设定\n{persona}\n"
    )
