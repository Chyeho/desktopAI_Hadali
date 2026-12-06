"""单元测试：情绪标签解析与流式过滤 agent/graph/emotion.py"""
import time

from langchain_core.messages import AIMessage, HumanMessage

from backend.agent.graph.agent_node import _with_emotion_examples, finalize_reply
from backend.agent.graph.emotion import (
    EmotionStreamFilter,
    parse_emotion_tag,
    strip_stage_directions,
)
from backend.agent.graph.runner import CompanionGraphAgent


class TestParseEmotionTag:
    """parse_emotion_tag"""

    def test_valid_tag(self):
        emotion, reply = parse_emotion_tag("[emotion:happy]\n今天真开心")
        assert emotion == "happy"
        assert reply == "今天真开心"

    def test_tag_with_equals_and_spaces(self):
        emotion, reply = parse_emotion_tag("  [emotion = shy]  你好呀")
        assert emotion == "shy"
        assert reply == "你好呀"

    def test_missing_tag_falls_back_to_neutral(self):
        emotion, reply = parse_emotion_tag("今天有点累")
        assert emotion == "neutral"
        assert reply == "今天有点累"

    def test_unknown_tag_falls_back_to_neutral(self):
        emotion, reply = parse_emotion_tag("[emotion:unknown_xx]\n嗯嗯")
        assert emotion == "neutral"
        assert reply == "嗯嗯"

    def test_empty_content(self):
        assert parse_emotion_tag("") == ("neutral", "")

    def test_lowercase_tag(self):
        emotion, reply = parse_emotion_tag("[emotion:SAD]\n有点难过")
        assert emotion == "sad"
        assert reply == "有点难过"

    def test_chinese_placeholder_tag_is_stripped(self):
        """模型原样抄回占位“标签”时也必须剥离，只回退 neutral"""
        emotion, reply = parse_emotion_tag("[emotion:标签]\n我在听呢")
        assert emotion == "neutral"
        assert reply == "我在听呢"

    def test_fullwidth_brackets_and_colon(self):
        emotion, reply = parse_emotion_tag("［emotion：happy］\n今天真开心")
        assert emotion == "happy"
        assert reply == "今天真开心"

    def test_backtick_wrapped_tag(self):
        emotion, reply = parse_emotion_tag("`[emotion:happy]`\n今天真开心")
        assert emotion == "happy"
        assert reply == "今天真开心"

    def test_markdown_and_quote_wrapped_tag(self):
        emotion, reply = parse_emotion_tag('**[emotion:shy]**\n“你好呀”')
        assert emotion == "shy"
        assert reply == "“你好呀”"

    def test_tag_with_trailing_space_only(self):
        emotion, reply = parse_emotion_tag("[emotion:relaxed]   ")
        assert emotion == "relaxed"
        assert reply == ""

    def test_bare_emotion_tag(self):
        """模型省略 emotion: 前缀时输出 [happy]，也必须剥离"""
        emotion, reply = parse_emotion_tag("[happy]哦哦，打游戏放松一下挺好的～")
        assert emotion == "happy"
        assert reply == "哦哦，打游戏放松一下挺好的～"

    def test_bare_emotion_tag_fullwidth(self):
        emotion, reply = parse_emotion_tag("［relaxed］那就好～")
        assert emotion == "relaxed"
        assert reply == "那就好～"

    def test_bare_emotion_tag_parentheses(self):
        emotion, reply = parse_emotion_tag("（shy）你好呀")
        assert emotion == "shy"
        assert reply == "你好呀"

    def test_bare_non_emotion_bracket_passthrough(self):
        """普通方括号文本不能被当成情绪标签"""
        emotion, reply = parse_emotion_tag("[笑哭] 哈哈")
        assert emotion == "neutral"
        assert reply == "[笑哭] 哈哈"

    def test_chinese_emotion_value_normalized(self):
        """模型输出中文情绪词时也要映射到合法标签"""
        assert parse_emotion_tag("[emotion:兴奋]\n好开心") == ("excited", "好开心")
        assert parse_emotion_tag("[emotion:难过]\n呜呜") == ("sad", "呜呜")

    def test_emotion_noun_form_normalized(self):
        """happiness / excitement 这类名词形式也要识别"""
        assert parse_emotion_tag("[emotion:happiness]\n嘿嘿") == ("happy", "嘿嘿")
        assert parse_emotion_tag("[emotion:excitement]\n哇") == ("excited", "哇")

    def test_emotion_value_with_modifier_normalized(self):
        """带修饰或标点的情绪词用子串兜底"""
        assert parse_emotion_tag("[emotion:excited!]\n哇哦") == ("excited", "哇哦")
        assert parse_emotion_tag("[emotion:有点开心]\n嘿嘿") == ("happy", "嘿嘿")

    def test_bare_chinese_emotion_tag(self):
        """裸标签也支持中文：[开心]"""
        assert parse_emotion_tag("[开心]今天真好") == ("happy", "今天真好")


class TestEmotionStreamFilter:
    """EmotionStreamFilter 流式剥离"""

    def test_tag_in_one_token(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("[emotion:happy]\n今天真好") == "今天真好"
        assert filter_.feed("呀") == "呀"
        assert filter_.flush() == ""

    def test_tag_split_across_tokens(self):
        filter_ = EmotionStreamFilter()
        outputs = [
            filter_.feed("[emot"),
            filter_.feed("ion:hap"),
            filter_.feed("py]\n"),
            filter_.feed("你好"),
        ]
        assert "".join(outputs) == "你好"

    def test_plain_text_passthrough(self):
        filter_ = EmotionStreamFilter()
        outputs = [
            filter_.feed("今天"),
            filter_.feed("也"),
            filter_.feed("要开心"),
        ]
        assert "".join(outputs) == "今天也要开心"

    def test_non_tag_bracket_text(self):
        filter_ = EmotionStreamFilter()
        outputs = [filter_.feed("[笑哭]"), filter_.feed(" 哈哈")]
        assert "".join(outputs) == "[笑哭] 哈哈"

    def test_leading_space_before_plain_text(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed(" 你好呀") == " 你好呀"

    def test_flush_returns_pending_plain_text(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("   ") == ""
        assert filter_.flush() == "   "

    def test_flush_after_tag_returns_empty(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("[emotion:calm]") == ""
        assert filter_.flush() == ""

    def test_backtick_wrapped_tag_split_across_tokens(self):
        """反引号包装 + 跨 token 拆分也不能泄漏标签"""
        filter_ = EmotionStreamFilter()
        outputs = [
            filter_.feed("`[emot"),
            filter_.feed("ion:happy]`\n"),
            filter_.feed("你好"),
        ]
        assert "".join(outputs) == "你好"

    def test_fullwidth_tag_in_one_token(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("【emotion：shy】\n你好") == "你好"

    def test_chinese_placeholder_tag_in_stream(self):
        filter_ = EmotionStreamFilter()
        outputs = [filter_.feed("[emotion:标签]\n"), filter_.feed("我在听呢")]
        assert "".join(outputs) == "我在听呢"

    def test_wrapper_only_buffered_until_tag(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("`") == ""
        assert filter_.feed("[emotion:happy]`\n") == ""
        assert filter_.feed("你好") == "你好"

    def test_wrapper_before_plain_text_passthrough(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("**你好") == "**你好"

    def test_wrapper_before_non_tag_bracket(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("`[笑哭]`") == "`[笑哭]`"

    def test_bare_tag_in_one_token(self):
        filter_ = EmotionStreamFilter()
        assert filter_.feed("[happy]哦哦，打游戏挺好") == "哦哦，打游戏挺好"

    def test_bare_tag_split_across_tokens(self):
        filter_ = EmotionStreamFilter()
        outputs = [
            filter_.feed("[hap"),
            filter_.feed("py]"),
            filter_.feed("那就好～"),
        ]
        assert "".join(outputs) == "那就好～"

    def test_bare_non_emotion_bracket_in_stream(self):
        filter_ = EmotionStreamFilter()
        outputs = [filter_.feed("[笑哭]"), filter_.feed(" 哈哈")]
        assert "".join(outputs) == "[笑哭] 哈哈"

    def test_chinese_emotion_tag_split_across_tokens(self):
        filter_ = EmotionStreamFilter()
        outputs = [
            filter_.feed("[emotion:兴"),
            filter_.feed("奋]\n"),
            filter_.feed("好耶"),
        ]
        assert "".join(outputs) == "好耶"


class TestStripStageDirections:
    """正文动作/神态旁白清理"""

    def test_chinese_parenthetical_action_removed(self):
        assert strip_stage_directions("抱歉啦~（脸红）") == "抱歉啦~"

    def test_leading_action_removed(self):
        text = "（突然愣住，脸颊的红晕淡了一些）……是我不够好吗"
        assert strip_stage_directions(text) == "……是我不够好吗"

    def test_ascii_parenthetical_with_chinese_removed(self):
        assert strip_stage_directions("哼！(双手叉腰)不理你了") == "哼！不理你了"

    def test_kaomoji_preserved(self):
        text = "好开心呀 (｡･ω･｡)"
        assert strip_stage_directions(text) == text

    def test_english_parenthetical_preserved(self):
        text = "可以用 (Python) 写哦"
        assert strip_stage_directions(text) == text


class TestFinalizeReply:
    """finalize_reply 最终回复清洗"""

    def test_emotion_and_stage_direction_cleaned(self):
        message = AIMessage(content="[emotion:happy]\n好开心呀（蹦蹦跳跳）")
        result = finalize_reply(message)
        assert result.additional_kwargs["emotion"] == "happy"
        # 状态里保存干净正文；旁白被删除
        assert result.content.startswith("好开心呀")
        assert "蹦蹦跳跳" not in result.content


class TestWithEmotionExamples:
    """送入模型的历史上下文要带情绪标签示例"""

    def test_history_ai_without_tag_gets_prefix(self):
        messages = [
            HumanMessage(content="你好"),
            AIMessage(content="你好呀", additional_kwargs={"emotion": "happy"}),
        ]
        result = _with_emotion_examples(messages)
        assert result[1].content == "[emotion:happy]\n你好呀"

    def test_history_ai_already_tagged_untouched(self):
        messages = [AIMessage(content="[emotion:sad]\n呜呜")]
        result = _with_emotion_examples(messages)
        assert result[0].content == "[emotion:sad]\n呜呜"

    def test_history_human_untouched(self):
        messages = [HumanMessage(content="你好")]
        result = _with_emotion_examples(messages)
        assert result[0].content == "你好"


class TestBuildResultReply:
    """_build_result 必须返回剥离标签的干净 reply"""

    @staticmethod
    def _agent() -> CompanionGraphAgent:
        agent = CompanionGraphAgent.__new__(CompanionGraphAgent)
        agent.mode_config = {"name": "emotion"}
        return agent

    def test_reply_strips_tag_even_without_kwargs_emotion(self):
        message = AIMessage(content="[emotion:标签]\n我在听呢")
        result = self._agent()._build_result([message], [], time.perf_counter())
        assert result["reply"] == "我在听呢"
        assert result["emotion"] == "neutral"

    def test_reply_strips_bare_tag(self):
        message = AIMessage(content="[happy]哦哦，打游戏挺好")
        result = self._agent()._build_result([message], [], time.perf_counter())
        assert result["reply"] == "哦哦，打游戏挺好"
        assert result["emotion"] == "happy"

    def test_reply_clean_and_emotion_kept_from_kwargs(self):
        message = AIMessage(
            content="**[emotion:happy]**\n今天真开心",
            additional_kwargs={"emotion": "happy"},
        )
        result = self._agent()._build_result([message], [], time.perf_counter())
        assert result["reply"] == "今天真开心"
        assert result["emotion"] == "happy"
