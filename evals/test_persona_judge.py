'''人格漂移 rubric 冒烟（骨架）

只校验 rubric 与提示词可加载；真实 LLM 评分默认跳过（judge marker）。
'''
import pytest

from evals.judges.persona_judge import build_judge_prompt, load_rubric
from evals.judges.switching_judge import build_switching_prompt, load_switching_rubric


@pytest.mark.judge
def test_persona_rubric_has_anchors():
    rubric = load_rubric()
    for anchor in ("5", "4", "3", "2", "1"):
        assert anchor in rubric
    prompt = build_judge_prompt("我在呢，慢慢说。", persona="你是哈达莉")
    assert "待评分回复" in prompt and "哈达莉" in prompt


@pytest.mark.judge
def test_switching_rubric_has_anchors():
    rubric = load_switching_rubric()
    for anchor in ("5", "4", "3", "2", "1"):
        assert anchor in rubric
    prompt = build_switching_prompt(
        "都整理好啦，要不要先歇一会儿？", tool_summary="list_notes", persona="你是哈达莉"
    )
    assert "待评分回复" in prompt and "工具任务摘要" in prompt
