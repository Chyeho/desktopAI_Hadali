"""单元测试：客户端 TTS（T4-A）

覆盖：文本清理、播放器会话管理、状态机（connecting/ready/down）、
分段切分（标点 / 长度 / 尾段 flush）、down 不调用合成、致命错误停止重连。
"""
import pytest

from client.voice import tts


class _FakePlayer:
    """不触碰声卡的播放器替身"""

    def __init__(self):
        self.session = None
        self.ended = []

    def clear(self):
        pass

    def begin(self):
        pass

    def set_session(self, session):
        self.session = session

    def enqueue(self, pcm, session=None):
        pass

    def end(self, session=None):
        self.ended.append(session)


class TestCleanText:
    def test_plain_text_unchanged(self):
        assert tts._clean_text("你好，我是哈达莉") == "你好，我是哈达莉"

    def test_removes_emoji(self):
        result = tts._clean_text("你好😄世界🎉")
        assert "😄" not in result and "🎉" not in result
        assert "你好" in result and "世界" in result

    def test_removes_markdown_symbols(self):
        result = tts._clean_text("**加粗** `代码` _斜体_ ~删除~ #标题")
        for sym in ("*", "`", "_", "~", "#"):
            assert sym not in result

    def test_only_emoji_returns_empty(self):
        assert tts._clean_text("😄🎉😍") == ""


class TestStreamPlayer:
    def test_set_and_get_session(self):
        player = tts._StreamPlayer()
        player.set_session(42)
        assert player.session == 42

    def test_enqueue_wrong_session_dropped(self):
        player = tts._StreamPlayer()
        player.set_session(1)
        import numpy as np
        player.enqueue(np.zeros(100, dtype="float32"), session=2)
        assert player._queue.empty()


class TestSegmentBuffer:
    def test_first_short_sentence_merges_until_threshold(self):
        buf = tts.SegmentBuffer()
        # 首段至少 6 字才在标点切；「你好。」只有 3 字，先合并
        assert buf.push("你好。") == []
        assert buf.push("今天天气不错。") == ["你好。今天天气不错。"]

    def test_first_segment_hard_cut(self):
        buf = tts.SegmentBuffer()
        assert buf.push("一" * 20) == ["一" * 12]

    def test_later_segments_require_min_length(self):
        buf = tts.SegmentBuffer()
        assert buf.push("你好。今天天气不错。") == ["你好。今天天气不错。"]
        # 后续段至少 24 字才切，短句继续合并
        assert buf.push("好。") == []
        segment = buf.push("一" * 30 + "。")
        assert segment == ["好。" + "一" * 30 + "。"]

    def test_later_segment_hard_cut(self):
        buf = tts.SegmentBuffer()
        buf.push("你好。今天天气不错。")
        assert buf.push("一" * 60) == ["一" * 48]
        assert buf.flush() == "一" * 12

    def test_keeps_incomplete_tail(self):
        buf = tts.SegmentBuffer()
        assert buf.push("你好。今天") == []
        assert buf.flush() == "你好。今天"

    def test_split_by_max_length_without_punctuation(self):
        buf = tts.SegmentBuffer(max_len=10)
        segments = buf.push("一" * 25)
        assert [len(s) for s in segments] == [10, 10]
        assert buf.flush() == "一" * 5

    def test_trailing_quote_follows_punctuation(self):
        buf = tts.SegmentBuffer()
        assert buf.push("你好。今天天气不错。”") == ["你好。今天天气不错。”"]

    def test_flush_empty_returns_empty(self):
        buf = tts.SegmentBuffer()
        assert buf.flush() == ""


class TestStatusMachine:
    def test_initial_status_connecting(self):
        assert tts.TTSService().status == tts.STATUS_CONNECTING

    def test_ready_down_transitions(self):
        service = tts.TTSService()
        service._set_ready()
        assert service.status == tts.STATUS_READY
        service._set_down("boom")
        assert service.status == tts.STATUS_DOWN
        assert service.last_error == "boom"

    def test_warmup_without_key_marks_down(self, monkeypatch):
        monkeypatch.setattr(tts, "DASHSCOPE_API_KEY", "")
        service = tts.TTSService()
        service._warmup()
        assert service.status == tts.STATUS_DOWN

    def test_fatal_down_skips_reconnect(self, monkeypatch):
        monkeypatch.setattr(tts, "DASHSCOPE_API_KEY", "fake-key")
        service = tts.TTSService()
        service._set_down("crash", fatal=True)
        service._maybe_reconnect()
        assert service.status == tts.STATUS_DOWN


class TestSpeechGating:
    def test_down_does_not_synthesize(self, monkeypatch):
        monkeypatch.setattr(tts, "DASHSCOPE_API_KEY", "")
        called = []
        monkeypatch.setattr(tts, "_speak_with_dashscope", lambda *a: called.append(a) or True)

        service = tts.TTSService()
        service._set_down("down")
        service.speak("你好。")
        assert service.feed("你好。") is False
        assert called == []

    def test_ready_feed_enqueues_segments(self, monkeypatch):
        monkeypatch.setattr(tts, "_player", _FakePlayer())
        monkeypatch.setattr(tts.TTSService, "_ensure_synth", lambda self: None)

        service = tts.TTSService()
        service._set_ready()
        assert service.feed("今天天气不错。我们出去走走吧。") is True

        items = []
        while not service._synth_queue.empty():
            items.append(service._synth_queue.get_nowait())
        assert items[0][1] == "今天天气不错。"

        service.flush()
        remaining = []
        while not service._synth_queue.empty():
            remaining.append(service._synth_queue.get_nowait())
        assert remaining[0][1] == "我们出去走走吧。"
        assert remaining[-1][1] is tts._END_SIGNAL


class _BacklogPlayer(_FakePlayer):
    """可控制积压时长的播放器替身"""

    def __init__(self, seconds):
        super().__init__()
        self.seconds = seconds
        self.waits = 0

    def pending_seconds(self):
        return self.seconds

    def wait_progress(self, timeout=0.1):
        self.waits += 1
        self.seconds = 0


class TestBackpressure:
    def test_waits_until_backlog_drains(self, monkeypatch):
        player = _BacklogPlayer(30.0)
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)
        service = tts.TTSService()
        service._set_ready()
        service._streaming = True

        service.wait_capacity()
        assert player.waits >= 1
        assert player.pending_seconds() == 0

    def test_down_returns_immediately(self, monkeypatch):
        player = _BacklogPlayer(30.0)
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)
        service = tts.TTSService()
        service._set_down("down")
        service._streaming = True

        service.wait_capacity()
        assert player.waits == 0

    def test_not_streaming_returns_immediately(self, monkeypatch):
        player = _BacklogPlayer(30.0)
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)
        service = tts.TTSService()
        service._set_ready()

        service.wait_capacity()
        assert player.waits == 0


class _ErrorChunk:
    """模拟 DashScope 返回的错误块（output 为空，携带 status/code/message）"""

    output = None
    status_code = 404
    code = "InvalidParameter"
    message = "Model not exist."


class _FakeDashscope:
    base_http_api_url = ""

    class MultiModalConversation:
        @staticmethod
        def call(**kwargs):
            return iter([_ErrorChunk()])


class TestSynthesisErrors:
    def test_error_chunk_is_surfaced(self, monkeypatch, capsys):
        player = _FakePlayer()
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)

        assert tts._speak_with_qwen_tts(_FakeDashscope, "你好", 1) is False
        out = capsys.readouterr().out
        assert "qwen3-tts 返回错误" in out
        assert "Model not exist" in out


def _wav_b64(seconds=0.1):
    """生成一小段 24kHz WAV 音频并 base64 编码（模拟 DashScope 首块音频）"""
    import base64
    import io

    import numpy as np
    import soundfile as sf

    pcm = np.zeros(int(24000 * seconds), dtype=np.float32)
    buf = io.BytesIO()
    sf.write(buf, pcm, 24000, format="WAV", subtype="PCM_16")
    return base64.b64encode(buf.getvalue()).decode()


class _AudioChunk:
    """模拟带音频数据的正常响应块"""

    status_code = 200

    def __init__(self, data):
        from types import SimpleNamespace
        self.output = SimpleNamespace(audio=SimpleNamespace(data=data))


class _StreamThenRaise:
    """先吐出若干块，再抛出指定异常，模拟流中途断开"""

    def __init__(self, chunks, exc):
        self._chunks = list(chunks)
        self._exc = exc

    def __iter__(self):
        return self

    def __next__(self):
        if self._chunks:
            return self._chunks.pop(0)
        raise self._exc


class _ScriptedDashscope:
    """按脚本依次返回响应流，并记录 call 次数"""

    base_http_api_url = ""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0
        outer = self

        class _MultiModalConversation:
            @staticmethod
            def call(**kwargs):
                outer.calls += 1
                return outer._responses.pop(0)

        self.MultiModalConversation = _MultiModalConversation


class TestSynthesisNetworkResilience:
    """流式合成遇到瞬时网络异常时的韧性处理"""

    def test_partial_stream_interrupt_keeps_played_audio(self, monkeypatch, capsys):
        import requests

        player = _FakePlayer()
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)

        exc = requests.exceptions.ReadTimeout("read timed out")
        dashscope = _ScriptedDashscope([
            _StreamThenRaise([_AudioChunk(_wav_b64())], exc),
        ])
        assert tts._speak_with_qwen_tts(dashscope, "第三句话。", 1) is True
        assert dashscope.calls == 1   # 已播出部分，不重试
        assert "保留已播部分" in capsys.readouterr().out

    def test_timeout_before_audio_retries_once(self, monkeypatch, capsys):
        import requests

        player = _FakePlayer()
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)

        exc = requests.exceptions.ReadTimeout("read timed out")
        dashscope = _ScriptedDashscope([
            _StreamThenRaise([], exc),
            iter([_AudioChunk(_wav_b64())]),
        ])
        assert tts._speak_with_qwen_tts(dashscope, "你好", 1) is True
        assert dashscope.calls == 2
        assert "重试一次" in capsys.readouterr().out

    def test_timeout_twice_returns_false(self, monkeypatch):
        import requests

        player = _FakePlayer()
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)

        exc = requests.exceptions.ReadTimeout("read timed out")
        dashscope = _ScriptedDashscope([
            _StreamThenRaise([], exc),
            _StreamThenRaise([], exc),
        ])
        assert tts._speak_with_qwen_tts(dashscope, "你好", 1) is False
        assert dashscope.calls == 2

    def test_non_transient_error_is_raised(self, monkeypatch):
        player = _FakePlayer()
        player.set_session(1)
        monkeypatch.setattr(tts, "_player", player)

        dashscope = _ScriptedDashscope([
            _StreamThenRaise([], ValueError("bad request")),
        ])
        with pytest.raises(ValueError):
            tts._speak_with_qwen_tts(dashscope, "你好", 1)
