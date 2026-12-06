"""
聊天机器人语音合成模块（TTS，client 表现层）

T4-A 改造要点（见 `5_工具治理与人格一致性/工具治理与人格一致性执行文档.md`）：
- 单例 `TTSService` 维护 `connecting / ready / down` 状态，应用启动后台热启动；
- 删除 edge-tts 兜底（D10）：qwen3-tts 失败即 `down`，只显示文字，不换音色；
- 流式分段合成（D13）：按标点 / 长度阈值切句，段间严格保序播放；
- 状态经 `/v1/chat` 请求体 `tts_status` 上报，后端只读不管理生命周期（D9）。

合成与播放均在后台线程执行，不阻塞桌宠 UI；播放与生命周期始终在客户端。
"""
import base64
import io
import itertools
import queue
import re
import threading
import time
import traceback

import numpy as np

from utils.env_utils import load_env
from utils.path_tool import get_abs_path

# .env 位于项目根目录（按项目根定位，保证任意工作目录启动均可找到）
_ENV_PATH = get_abs_path('.env')

# 缺失 .env 时使用空配置：此时 TTS 处于 down（无 key 不合成，也不兜底）
_ENV = load_env(_ENV_PATH, missing_ok=True)

# ---- 配置常量 ----
# 阿里云百炼 qwen3-tts（云端多语言，需 API Key）
DASHSCOPE_API_KEY = _ENV.get('DASHSCOPE_API_KEY', '').strip()
DASHSCOPE_MODEL = _ENV.get('DASHSCOPE_MODEL', 'qwen3-tts-flash').strip() or 'qwen3-tts-flash'
DASHSCOPE_VOICE = _ENV.get('DASHSCOPE_VOICE', 'Cherry').strip() or 'Cherry'
# 单次合成请求超时（秒）：网络卡住时快速失败并转入 down，避免合成线程被长期占用
try:
    TTS_REQUEST_TIMEOUT = float(_ENV.get('TTS_REQUEST_TIMEOUT', '20') or 20)
except ValueError:
    TTS_REQUEST_TIMEOUT = 20.0

# ---- 状态常量 ----
STATUS_CONNECTING = 'connecting'
STATUS_READY = 'ready'
STATUS_DOWN = 'down'

# 不传状态时的默认值（服务端按 ready 处理，向后兼容）
DEFAULT_STATUS = STATUS_READY

# 不适合朗读的字符（emoji / 常见 markdown 符号），避免 TTS 读出乱码
_UNSPEAKABLE_RE = re.compile(
    '['                                  # emoji 范围
    '\U0001F300-\U0001FAFF'
    '\U00002600-\U000027BF'
    '\U0001F900-\U0001F9FF'
    '\U0000FE00-\U0000FE0F'
    '\U0001F1E6-\U0001F1FF'
    '*`_~#'                              # markdown 强调/标题符号
    ']'
)

# 句子结束标点：命中后还要满足段长阈值才切分，避免短句独立合成导致语气一惊一乍
_SENTENCE_END = set('。！？!?；;\n…')
# 紧跟标点的收尾符号：切分时一并带上，避免引号/括号落到下一段开头
_CLOSING_CHARS = set('”’」』）)】》"\'')


class SegmentBuffer:
    """流式增量 → 合成段缓冲（动态分段）

    - 首段：`first_min` 字符起允许在标点切分，最长 `first_max` 字硬切，保证快速开口；
    - 后续段：至少 `min_len` 字才在标点切分，最长 `max_len` 字硬切；
    - 短句（如「嗯。」）自动并入下一段，减少 TTS 每段重新定调造成的情绪起伏；
    - `flush()` 返回剩余尾段。
    """

    FIRST_MIN = 6
    FIRST_MAX = 12
    MIN_LEN = 24
    MAX_LEN = 48

    def __init__(self, max_len: int | None = None,
                 first_min: int = FIRST_MIN, first_max: int = FIRST_MAX,
                 min_len: int = MIN_LEN):
        # max_len 兼容旧调用：显式传入时视为后续段上限，且关闭短句合并
        if max_len is not None:
            self.first_max = max_len
            self.max_len = max_len
            self.first_min = 1
            self.min_len = 1
        else:
            self.first_max = first_max
            self.max_len = max_len or self.MAX_LEN
            self.first_min = first_min
            self.min_len = min_len
        self._buf = ''
        self._count = 0

    def push(self, delta: str) -> list[str]:
        """追加增量文本，返回本轮可立即合成的完整段"""
        self._buf += delta or ''
        segments: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            piece = self._buf[:cut].strip()
            self._buf = self._buf[cut:]
            if piece:
                segments.append(piece)
                self._count += 1
        return segments

    def _find_cut(self) -> int | None:
        """返回可切分位置（不含），无可切分点返回 None"""
        first = self._count == 0
        min_len = self.first_min if first else self.min_len
        max_len = self.first_max if first else self.max_len
        for i, ch in enumerate(self._buf):
            n = i + 1
            if ch in _SENTENCE_END and n >= min_len:
                end = n
                while end < len(self._buf) and self._buf[end] in _CLOSING_CHARS:
                    end += 1
                return end
            if n >= max_len:
                return max_len
        return None

    def flush(self) -> str:
        """取出并清空剩余尾段（流结束时调用）"""
        tail = self._buf.strip()
        self._buf = ''
        return tail

    def reset(self) -> None:
        self._buf = ''
        self._count = 0


class _StreamPlayer:
    """流式 PCM 音频播放器：后台线程消费队列并写入声卡，不阻塞调用方

    - begin() 启动播放线程；enqueue() 追加音频块（float32 单声道）；end() 结束本次播报
    - clear() 打断当前播报（供新播报抢占旧播报使用）
    """

    SAMPLE_RATE = 32000   # 统一播放采样率；各服务输出会重采样到该采样率
    CHANNELS = 1

    def __init__(self):
        self._queue = queue.Queue()
        self._stop = threading.Event()
        self._thread = None
        self._stream = None
        self._stream_lock = threading.Lock()
        self._session = None   # 当前有效会话 ID；不匹配的音频块一律丢弃
        # 待播放音频帧数（已入队、尚未写入声卡），用于背压估算“还差几秒播完”
        self._pending_frames = 0
        self._cond = threading.Condition()

    def set_session(self, session: int):
        """设置当前有效会话 ID：只有携带该 ID 的音频块才会被播放，其余视为陈旧数据丢弃"""
        self._session = session

    @property
    def session(self) -> int:
        """当前有效会话 ID（供合成线程判断自己的会话是否已被取代）"""
        return self._session

    def begin(self):
        """启动播放线程（若未启动）；启动前清空可能残留的数据"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._drain()
        self._thread = threading.Thread(target=self._writer, daemon=True, name='tts-player')
        self._thread.start()

    def enqueue(self, pcm: np.ndarray, session: int = None):
        """追加一段 float32 单声道音频（非阻塞）。

        携带 session 的块必须与当前有效会话一致，否则说明是
        被新播报打断后残留的陈旧音频（如旧会话仍在合成），直接丢弃。
        """
        if session is not None and session != self._session:
            return
        self._queue.put(pcm)
        with self._cond:
            self._pending_frames += len(pcm)
            self._cond.notify_all()

    def pending_seconds(self) -> float:
        """尚未播放的音频时长（秒）；背压判断用"""
        with self._cond:
            return self._pending_frames / float(self.SAMPLE_RATE)

    def wait_progress(self, timeout: float = 0.1) -> None:
        """等待播放进度（有新音频写入或被清空时唤醒），最多阻塞 timeout 秒"""
        with self._cond:
            self._cond.wait(timeout)

    def _consume(self, frames: int) -> None:
        with self._cond:
            self._pending_frames = max(0, self._pending_frames - frames)
            self._cond.notify_all()

    def end(self, session: int = None):
        """结束当前播报：播放完队列中剩余音频后播放线程自动退出。

        仅当传入的 session 仍是当前有效会话时才放入结束哨兵，
        避免陈旧会话的结束信号错误终止新会话的播放。
        """
        if session is not None and session != self._session:
            return
        self._queue.put(None)

    def clear(self):
        """打断当前播报：立即停止播放并清空未播放的数据"""
        self._stop.set()
        self._queue.put(None)
        self._drain()
        with self._stream_lock:
            stream = self._stream
            self._stream = None
        if stream:
            try:
                stream.abort()   # 立即中断正在进行的播放（释放被阻塞的 write）
            except Exception:
                pass
        thread, self._thread = self._thread, None
        if thread and thread.is_alive():
            thread.join(timeout=2.0)

    def _drain(self):
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        # 队列已清空，待播放音频归零并唤醒背压等待方
        with self._cond:
            self._pending_frames = 0
            self._cond.notify_all()

    def _writer(self):
        """播放线程：从队列取音频块写入声卡"""
        import sounddevice as sd
        stream = None
        try:
            stream = sd.OutputStream(
                samplerate=self.SAMPLE_RATE,
                channels=self.CHANNELS,
                dtype='float32',
                blocksize=1024,
            )
            stream.start()
            with self._stream_lock:
                self._stream = stream
            while not self._stop.is_set():
                try:
                    chunk = self._queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                if chunk is None:
                    break
                stream.write(np.asarray(chunk, dtype=np.float32).reshape(-1))
                self._consume(len(chunk))
        except Exception as e:
            print(f"[TTS] 音频播放出错: {e}")
        finally:
            with self._stream_lock:
                if self._stream is stream:
                    self._stream = None
            if stream:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass


_player = _StreamPlayer()

# 会话 ID 计数器：每次播报分配一个新 ID，用于丢弃被取代的陈旧会话残留音频
_session_counter = itertools.count(1)


# ==================== qwen3-tts（阿里云百炼，云端多语言，需 API Key） ====================

def _speak_with_dashscope(text: str, session: int) -> bool:
    """使用阿里云百炼 qwen3-tts 合成并播放（多语言混说，无需本地显卡）

    按模型名自动选择接入方式：
    - qwen3-tts-* / qwen-tts*（Qwen-TTS 声音设计/复刻等）：HTTP 流式（MultiModalConversation）
    - 其他（cosyvoice-* / qwen-audio-3.0-tts-*）：WebSocket（SpeechSynthesizer）
    未配置 DASHSCOPE_API_KEY 或未安装 dashscope 库时直接返回 False（不抛异常）。
    """
    if not DASHSCOPE_API_KEY:
        print("[TTS] 未配置 DASHSCOPE_API_KEY，跳过 qwen3-tts")
        return False
    try:
        import dashscope
    except ImportError:
        print("[TTS] 未安装 dashscope 库（pip install dashscope），跳过 qwen3-tts")
        return False

    if DASHSCOPE_MODEL.startswith('qwen3-tts') or DASHSCOPE_MODEL.startswith('qwen-tts'):
        return _speak_with_qwen_tts(dashscope, text, session)
    return _speak_with_cosyvoice_ws(dashscope, text, session)


def _is_transient_network_error(exc: Exception) -> bool:
    """是否为可重试的瞬时网络异常（读超时 / 连接中断 / 分块传输中断）"""
    try:
        import requests
    except ImportError:   # dashscope 依赖 requests，正常不会走到
        return isinstance(exc, (TimeoutError, ConnectionError))
    return isinstance(exc, (
        requests.exceptions.Timeout,
        requests.exceptions.ConnectionError,
        requests.exceptions.ChunkedEncodingError,
    ))


def _speak_with_qwen_tts(dashscope, text: str, session: int, _retry: bool = True) -> bool:
    """Qwen-TTS 系列（HTTP 流式）：MultiModalConversation 边收边播

    输出格式：首块为带 WAV 头的音频（24kHz），后续块为裸 int16 PCM。

    网络韧性：
    - 流中途超时/断流但已播出部分音频：保留已播部分并返回成功，下一段继续播；
    - 尚未收到任何音频就失败：重试一次，仍失败才判定本段失败（由调用方转 down）。
    """
    import soundfile as sf
    import soxr

    dashscope.base_http_api_url = 'https://dashscope.aliyuncs.com/api/v1'
    try:
        response = dashscope.MultiModalConversation.call(
            model=DASHSCOPE_MODEL,
            api_key=DASHSCOPE_API_KEY,
            text=text,
            voice=DASHSCOPE_VOICE,
            stream=True,
            request_timeout=TTS_REQUEST_TIMEOUT,
        )
    except Exception as e:
        print(f"[TTS] qwen3-tts 合成出错: {e}")
        if _retry and session == _player.session and _is_transient_network_error(e):
            print("[TTS] 网络瞬时异常，重试一次")
            return _speak_with_qwen_tts(dashscope, text, session, _retry=False)
        return False

    produced = False
    first = True
    rate = 24000   # Qwen-TTS 流式输出默认 24kHz
    try:
        for chunk in response:
            if session != _player.session:   # 会话已被新播报取代，提前退出
                return produced
            status = getattr(chunk, 'status_code', None)
            if status is not None and int(status) >= 400:
                print(f"[TTS] qwen3-tts 返回错误：status={status} "
                      f"code={getattr(chunk, 'code', None)} "
                      f"message={getattr(chunk, 'message', None)}")
                return False
            if chunk.output is None:
                continue
            audio = getattr(chunk.output, 'audio', None)
            if not audio:
                continue
            raw = base64.b64decode(audio.data)
            if not raw:
                continue
            if first:
                # 首个音频块带 WAV 头：用 soundfile 解码并读取实际采样率
                try:
                    wav, rate = sf.read(io.BytesIO(raw), dtype='float32')
                    pcm = np.asarray(wav, dtype=np.float32)
                    if pcm.ndim > 1:
                        pcm = pcm[:, 0]
                except Exception:
                    return produced
                first = False
            else:
                # 后续块为裸 int16 PCM
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32767.0
            produced = True
            if rate != _StreamPlayer.SAMPLE_RATE:
                pcm = soxr.resample(pcm, rate, _StreamPlayer.SAMPLE_RATE)
            block = int(_StreamPlayer.SAMPLE_RATE * 0.1)
            for i in range(0, len(pcm), block):
                if session != _player.session:
                    break
                _player.enqueue(pcm[i:i + block], session)
    except Exception as e:
        if not _is_transient_network_error(e):
            raise
        if produced:
            # 已播出部分内容：保留该段已合成音频，保持服务可用，后续段继续
            print(f"[TTS] 合成流中断，保留已播部分：{e}")
            return True
        if _retry and session == _player.session:
            print(f"[TTS] 合成流未返回音频即中断，重试一次：{e}")
            return _speak_with_qwen_tts(dashscope, text, session, _retry=False)
        print(f"[TTS] 合成流中断：{e}")
        return False
    if not produced:
        print(f"[TTS] qwen3-tts 未返回音频（model={DASHSCOPE_MODEL}, voice={DASHSCOPE_VOICE}）")
    return produced


def _speak_with_cosyvoice_ws(dashscope, text: str, session: int) -> bool:
    """CosyVoice / Qwen-Audio-TTS（WebSocket）：SpeechSynthesizer 非流式取整段 mp3 后播放"""
    from dashscope.audio.tts_v2 import SpeechSynthesizer
    import soundfile as sf
    import soxr

    dashscope.api_key = DASHSCOPE_API_KEY
    try:
        synthesizer = SpeechSynthesizer(model=DASHSCOPE_MODEL, voice=DASHSCOPE_VOICE)
        # 非流式调用：阻塞返回完整 mp3 音频（云端合成，对桌宠短文本足够快）
        mp3 = synthesizer.call(text)
    except Exception as e:
        print(f"[TTS] DashScope 合成出错: {e}")
        return False
    if not mp3:
        print("[TTS] DashScope 返回空音频")
        return False
    if session != _player.session:   # 合成期间会话可能已被新播报取代
        return False

    # 解码 mp3 → float32 单声道 PCM，并重采样到播放采样率
    pcm, rate = sf.read(io.BytesIO(mp3), dtype='float32')
    pcm = np.asarray(pcm, dtype=np.float32)
    if pcm.ndim > 1:
        pcm = pcm[:, 0]
    if rate != _StreamPlayer.SAMPLE_RATE:
        pcm = soxr.resample(pcm, rate, _StreamPlayer.SAMPLE_RATE)

    # 按 100ms 分块推入播放队列，实现边写边播
    block = int(_StreamPlayer.SAMPLE_RATE * 0.1)
    for i in range(0, len(pcm), block):
        if session != _player.session:
            break
        _player.enqueue(pcm[i:i + block], session)
    return True


# ==================== 文本清理 / 分段 ====================

def _clean_text(text: str) -> str:
    """清理不适合朗读的字符（emoji / markdown 符号）"""
    return _UNSPEAKABLE_RE.sub('', text).strip()


# 合成队列哨兵
_END_SIGNAL = object()
_STOP_SIGNAL = object()


class TTSService:
    """TTS 生命周期单例：状态机 + 热启动 + 分段流式合成

    状态：connecting → ready / down；ready 合成失败即 down（不回落 edge，D10）；
    down 状态下每次用户发消息尝试一次轻量重连。
    """

    def __init__(self):
        self._status = STATUS_CONNECTING
        self._last_error = ''
        self._status_lock = threading.Lock()
        self._buffer = SegmentBuffer()
        self._synth_queue: queue.Queue = queue.Queue()
        self._synth_thread = None
        self._streaming = False
        self._warm_started = False
        # 致命错误（连续合成失败超阈）后停止自动重连，避免无意义重试
        self._fatal = False
        self._failure_count = 0

    # 连续合成失败达到该阈值即视为致命错误，停止自动重连
    FATAL_FAILURE_THRESHOLD = 3

    # 背压：未播放音频最多领先该秒数，超过则暂停上游 token 下发
    def _max_ahead_seconds(self) -> float:
        try:
            return max(0.0, float(_ENV.get('TTS_MAX_AHEAD_SECONDS', '6') or 6))
        except ValueError:
            return 6.0

    # ---------- 状态 ----------
    @property
    def status(self) -> str:
        return self._status

    @property
    def last_error(self) -> str:
        return self._last_error

    def _set_ready(self) -> None:
        with self._status_lock:
            self._status = STATUS_READY
            self._last_error = ''

    def _set_down(self, reason: str, fatal: bool = False) -> None:
        with self._status_lock:
            self._status = STATUS_DOWN
            self._last_error = reason
            if fatal:
                self._fatal = True
        print(f"[TTS] 语音服务不可用：{reason}")

    # ---------- 热启动 ----------
    def start(self) -> None:
        """应用启动即调用：后台线程完成重库 import 与鉴权检查，不阻塞 UI"""
        if self._warm_started:
            return
        self._warm_started = True
        threading.Thread(target=self._warmup, daemon=True, name='tts-warmup').start()

    def _warmup(self) -> None:
        if not DASHSCOPE_API_KEY:
            self._set_down('未配置 DASHSCOPE_API_KEY')
            return
        try:
            import dashscope  # noqa: F401  重库 import 预热
        except Exception as exc:  # ImportError 或其他
            self._set_down(f'dashscope 不可用：{exc}')
            return
        self._set_ready()

    def _maybe_reconnect(self) -> None:
        """down 且配置了 key 时，尝试一次轻量重连（每次用户发消息触发）"""
        if self._fatal:
            return
        if self._status != STATUS_DOWN or not DASHSCOPE_API_KEY:
            return
        try:
            import dashscope  # noqa: F401
        except Exception:
            return
        self._set_ready()

    # ---------- 合成线程 ----------
    def _ensure_synth(self) -> None:
        if self._synth_thread is not None and self._synth_thread.is_alive():
            return
        self._synth_thread = threading.Thread(
            target=self._synth_loop, daemon=True, name='tts-synth'
        )
        self._synth_thread.start()

    def _synth_loop(self) -> None:
        while True:
            item = self._synth_queue.get()
            if item is _STOP_SIGNAL:
                return
            session, payload = item
            if session != _player.session:
                continue
            if payload is _END_SIGNAL:
                _player.end(session)
                self._streaming = False
                continue
            if self._status != STATUS_READY:
                continue
            try:
                ok = _speak_with_dashscope(payload, session)
            except Exception:
                traceback.print_exc()
                ok = False
            if ok:
                self._failure_count = 0
                continue
            if session != _player.session:
                continue
            self._failure_count += 1
            self._set_down(
                'qwen-tts 合成失败',
                fatal=self._failure_count >= self.FATAL_FAILURE_THRESHOLD,
            )

    def _enqueue(self, text: str) -> None:
        text = _clean_text(text)
        if not text:
            return
        session = _player.session
        if session is None:
            return
        self._synth_queue.put((session, text))

    # ---------- 对外接口 ----------
    def begin(self) -> None:
        """开始一轮新播报：新会话 + 重开播放器 + 清空分段缓冲"""
        session = next(_session_counter)
        _player.clear()
        _player.begin()
        _player.set_session(session)
        self._buffer.reset()
        self._streaming = True
        self._ensure_synth()

    def feed(self, delta: str) -> bool:
        """喂入流式增量；返回是否被接受（down 时不接受，UI 只显示文字）"""
        if not delta:
            return False
        if self._status != STATUS_READY:
            self._maybe_reconnect()
            if self._status != STATUS_READY:
                return False
        if not self._streaming:
            self.begin()
        for segment in self._buffer.push(delta):
            self._enqueue(segment)
        return True

    def flush(self) -> None:
        """流结束：合成尾段并结束本轮播放"""
        if not self._streaming:
            return
        tail = self._buffer.flush()
        if tail:
            self._enqueue(tail)
        session = _player.session
        if session is not None:
            self._synth_queue.put((session, _END_SIGNAL))

    def wait_capacity(self, timeout: float | None = None) -> None:
        """背压 gate：本轮语音积压超过阈值时阻塞调用线程，直到播放追上。

        - 仅在 `ready` 且本轮已进入流式合成时生效；
        - `down` / 未开始 / 已打断（会话变化）立即放行；
        - 由 SSE 消费线程调用，不阻塞 UI。
        """
        if self._status != STATUS_READY or not self._streaming:
            return
        session = _player.session
        deadline = None if timeout is None else time.monotonic() + timeout
        max_ahead = self._max_ahead_seconds()
        while (self._streaming and self._status == STATUS_READY
               and _player.session == session):
            if _player.pending_seconds() <= max_ahead:
                return
            if deadline is not None and time.monotonic() >= deadline:
                return
            _player.wait_progress(0.1)

    def speak(self, text: str) -> None:
        """播报一段完整文本（非阻塞）：内部分句后按顺序合成"""
        text = _clean_text(text)
        if not text:
            return
        if self._status != STATUS_READY:
            self._maybe_reconnect()
            if self._status != STATUS_READY:
                return
        self.begin()
        for segment in self._buffer.push(text):
            self._enqueue(segment)
        self.flush()

    def stop(self) -> None:
        """立即停止当前语音播报并清空未合成内容"""
        next(_session_counter)   # 使进行中的会话立即失效
        _player.clear()
        self._buffer.reset()
        self._streaming = False
        self._drain_queue()

    def _drain_queue(self) -> None:
        while True:
            try:
                self._synth_queue.get_nowait()
            except queue.Empty:
                return


# 模块级单例（应用启动后调用 start() 热启动）
_service = TTSService()


def status() -> str:
    """当前 TTS 状态：connecting / ready / down"""
    return _service.status


def start() -> None:
    """应用启动热启动（幂等、非阻塞）"""
    _service.start()


def begin() -> None:
    _service.begin()


def feed(delta: str) -> bool:
    return _service.feed(delta)


def flush() -> None:
    _service.flush()


def wait_capacity(timeout: float | None = None) -> None:
    """背压 gate（供传输层在发出 text.delta 前调用）"""
    _service.wait_capacity(timeout)


def speak(text: str) -> None:
    _service.speak(text)


def stop() -> None:
    _service.stop()


def _main_test() -> None:
    """播放一段中英混说测试文本，验证 qwen3-tts 链路

    用法：python -m client.voice.tts
    """
    import time
    text = "你好呀，我是你的 AI 助手哈达莉。This is a mixed language test, 中英混说也可以很自然。今天天气不错，要一起喝杯咖啡吗？"
    print("=" * 60)
    print(f"[TTS] qwen3-tts 模型: {DASHSCOPE_MODEL}，音色: {DASHSCOPE_VOICE}")
    print(f"[TTS] 测试文本: {text}")
    start()
    time.sleep(0.5)
    print(f"[TTS] 当前状态: {status()}")
    speak(text)
    time.sleep(0.5)
    print("[TTS] 测试结束")


if __name__ == '__main__':
    _main_test()
