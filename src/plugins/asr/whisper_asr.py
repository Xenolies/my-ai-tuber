"""faster-whisper + webrtcvad 的本地实时 ASR。

直播链路设计：
  - 后台线程持续读默认麦克风（可指定 input_device）
  - 每 30ms 一帧用 webrtcvad 判断是否有语音
  - 连续静音超过 silence_ms 视为一句结束，整段送 faster-whisper
  - 转写结果通过 BaseASR._emit 推给 LiveSession

被动接口 ``transcribe(audio_bytes)`` 也保留，用于 /pipeline 上传音频。
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

from .base import BaseASR

logger = logging.getLogger(__name__)

# webrtcvad 强约束：采样率必须是 8/16/32/48 kHz；帧长 10/20/30 ms
SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 480 samples
FRAME_BYTES = FRAME_SAMPLES * 2  # int16 = 2 bytes

# Whisper 静音/噪声幻觉高频短语（训练数据里常见结尾语，模型在无声时容易脑补）
_HALLUCINATION_PATTERNS: list[str] = [
    "谢谢观看",
    "感謝觀看",
    "謝謝觀看",
    "感谢收看",
    "字幕由",
    "请订阅",
    "订阅频道",
    "点赞关注",
    "下次再见",
    "下期再见",
    "拜拜",
    "再见",
]


def _is_hallucination(text: str) -> bool:
    """检测是否为 Whisper 在静音/噪声上的幻觉输出。"""
    t = text.strip()
    if not t:
        return True
    if len(t) <= 2 and t in ("你", "我", "他", "她", "是", "的", "了", "吗", "呢", "嗯", "啊", "哦"):
        return True
    for pat in _HALLUCINATION_PATTERNS:
        if pat in t:
            return True
    return False


class WhisperASR(BaseASR):
    """faster-whisper + webrtcvad 的本地实时 ASR。

    参数说明：
      - model_size: tiny/base/small/medium/large-v3
      - device: cuda / cpu
      - compute_type: cuda 推荐 float16；cpu 用 int8
      - vad_aggressiveness: 0~3，越大越严（把更多边缘音判为静音）
      - silence_ms: 静音多少毫秒判定一句结束
      - min_speech_ms: 一句最少要有这么多语音才转写（防止把咳嗽/敲键当一句）
    """

    name = "asr.whisper"

    def __init__(
        self,
        model_size: str = "base",
        device: str = "cuda",
        compute_type: str = "float16",
        language: str = "zh",
        input_device: str | int | None = None,
        vad_aggressiveness: int = 2,
        silence_ms: int = 600,
        min_speech_ms: int = 300,
        model_path: str | None = None,
        model_repo: str = "XXXXRT/faster-whisper",
        cache_dir: str | None = None,
        name: str | None = None,
    ) -> None:
        super().__init__(name)
        self._model_size = model_size
        self._device = device
        self._compute_type = compute_type
        self._language = language
        self._input_device = input_device
        self._vad_aggressiveness = int(vad_aggressiveness)
        self._silence_ms = int(silence_ms)
        self._min_speech_ms = int(min_speech_ms)
        self._model_path = model_path
        self._model_repo = model_repo
        self._cache_dir = cache_dir

        self._model: Any = None
        self._thread: threading.Thread | None = None
        self._running = threading.Event()

    def on_register(self) -> None:
        """加载 WhisperModel。

        模型来源优先级：
          1) ``model_path`` 显式指定的本地目录（绝对或相对仓库根）；
          2) 未指定时从 ModelScope 下载 ``model_repo``（默认 ``XXXXRT/faster-whisper``）
             到 ``cache_dir``（默认 ``models/asr_fast_whisper``），按 ``model_size``
             选子目录。

        失败不抛（让进程能起来），只是 model=None 后续 transcribe 返回空。
        但失败属于"用户最终会发现 ASR 不工作"的硬故障，日志用 error 级别。
        """
        logger.info("加载 Whisper 模型: size=%s device=%s", self._model_size, self._device)
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            logger.error("faster-whisper 未安装，ASR 将不可用: %s", e)
            return

        from pathlib import Path
        # 仓库根目录 = src/plugins/asr/whisper_asr.py 往上 4 层
        repo_root = Path(__file__).resolve().parents[3]

        load_path = self._resolve_model_path(repo_root)
        if load_path is None:
            return

        try:
            self._model = WhisperModel(
                load_path,
                device=self._device,
                compute_type=self._compute_type,
            )
            logger.info("WhisperModel 加载成功: %s (%s/%s) <- %s",
                        self._model_size, self._device, self._compute_type, load_path)
        except Exception as e:
            logger.error("WhisperModel 加载失败 (%s/%s)，ASR 将不可用: %s",
                         self._device, self._compute_type, e)
            self._model = None

    def _resolve_model_path(self, repo_root) -> str | None:
        """返回最终要传给 WhisperModel 的目录字符串；定位失败返回 None。"""
        from pathlib import Path

        # 1) 用户显式指定的本地模型目录
        if self._model_path:
            p = Path(self._model_path)
            if not p.is_absolute():
                p = repo_root / p
            if not (p / "model.bin").exists():
                logger.error("model_path 不含 model.bin，ASR 将不可用: %s", p)
                return None
            return str(p)

        # 2) ModelScope 下载流程
        try:
            from modelscope import snapshot_download
        except ImportError as e:
            logger.error("modelscope 未安装且未指定 model_path，无法获取 ASR 模型: %s", e)
            return None

        cache_dir = Path(self._cache_dir) if self._cache_dir else (repo_root / "models" / "asr_fast_whisper")
        if not cache_dir.is_absolute():
            cache_dir = repo_root / cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)

        try:
            model_dir = snapshot_download(self._model_repo, cache_dir=str(cache_dir))
        except Exception as e:
            logger.error("ModelScope 下载 %s 失败，ASR 将不可用: %s", self._model_repo, e)
            return None

        # XXXXRT/faster-whisper 子目录命名是 `faster-whisper-{size}` 或 `faster-distil-whisper-{size}`，
        # 不是裸 size。按候选前缀依次查找；都没命中再退化到根目录（单 size 仓库的情况）。
        size = self._model_size
        for sub in (f"faster-whisper-{size}", f"faster-distil-whisper-{size}", size):
            p = Path(model_dir) / sub
            if (p / "model.bin").exists():
                return str(p)
        if (Path(model_dir) / "model.bin").exists():
            return str(model_dir)
        logger.error("在下载目录中未找到 model.bin (size=%s)，ASR 将不可用: %s", size, model_dir)
        return None

    def on_unregister(self) -> None:
        self.stop()
        self._model = None

    # ---- 被动接口（处理上传音频字节） ----

    def transcribe(self, audio: bytes, **kwargs) -> str:
        if self._model is None:
            logger.warning("WhisperModel 未就绪，transcribe 返回空。请检查启动期的 ERROR 日志（模型下载或加载失败）。")
            return ""
        import io
        import numpy as np
        import soundfile as sf
        try:
            data, sr = sf.read(io.BytesIO(audio), dtype="float32")
        except Exception as e:
            logger.warning("解码音频失败: %s", e)
            return ""
        # 多声道→单声道（faster-whisper 只吃 mono）
        if data.ndim > 1:
            data = data.mean(axis=1)
        if sr != SAMPLE_RATE:
            data = self._resample(data, sr, SAMPLE_RATE)
        return self._transcribe_with_filter(data.astype(np.float32, copy=False))

    def _transcribe_with_filter(self, audio_f32) -> str:
        text = self._transcribe_array(audio_f32).strip()
        if _is_hallucination(text):
            return ""
        return text

    # ---- 主动接口（监听麦克风） ----

    def start(self) -> None:
        if self._running.is_set():
            return
        if self._model is None:
            raise RuntimeError("WhisperModel 未就绪，无法启动监听")
        # 提前检查依赖：sounddevice 缺 PortAudio、webrtcvad 缺编译
        try:
            import sounddevice  # noqa: F401
            import webrtcvad  # noqa: F401
        except ImportError as e:
            raise RuntimeError(f"缺少依赖: {e}")

        self._running.set()
        self._thread = threading.Thread(target=self._listen_loop, name="asr-whisper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if not self._running.is_set():
            return
        self._running.clear()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    # ---- 监听循环 ----

    def _listen_loop(self) -> None:
        """监听麦克风、VAD 切句、整段送 Whisper。"""
        import sounddevice as sd
        import webrtcvad

        vad = webrtcvad.Vad(self._vad_aggressiveness)
        # PortAudio 回调线程 → 内部队列 → 本线程消费，避免回调里做重活
        audio_q: queue.Queue = queue.Queue()

        def audio_callback(indata, frames, time_info, status):
            if status:
                logger.debug("sounddevice status: %s", status)
            # indata 是 cffi 缓冲，必须立即 bytes() 拷贝（缓冲下次回调会被复用）
            audio_q.put(bytes(indata))

        try:
            stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=FRAME_SAMPLES,
                dtype="int16",
                channels=1,
                device=self._input_device,
                callback=audio_callback,
            )
        except Exception as e:
            logger.error("打开麦克风失败: %s", e)
            self._running.clear()
            return

        # 状态机：speech_buf 累积当前句的 PCM；silence_run 用来判断"句尾"
        speech_buf = bytearray()
        silence_run_ms = 0
        speech_run_ms = 0
        in_speech = False

        with stream:
            while self._running.is_set():
                try:
                    # 0.5s 超时让 stop 信号能被检查到
                    frame = audio_q.get(timeout=0.5)
                except queue.Empty:
                    continue
                # 静音期间（TTS 正在播放）直接丢帧并复位状态机，避免：
                #   1) 把扬声器回声拼进 speech_buf
                #   2) TTS 结束瞬间 buf 里残留半句被 flush 出去
                if self._muted.is_set():
                    if speech_buf:
                        speech_buf.clear()
                    silence_run_ms = 0
                    speech_run_ms = 0
                    in_speech = False
                    continue
                if len(frame) < FRAME_BYTES:
                    continue
                # 多帧拼一起时按 FRAME_BYTES 切；webrtcvad 严格要求帧长
                for i in range(0, len(frame) - FRAME_BYTES + 1, FRAME_BYTES):
                    chunk = frame[i:i + FRAME_BYTES]
                    is_speech = vad.is_speech(chunk, SAMPLE_RATE)
                    if is_speech:
                        speech_buf.extend(chunk)
                        speech_run_ms += FRAME_MS
                        silence_run_ms = 0
                        in_speech = True
                    elif in_speech:
                        # 句中或句尾的静音：连续累计，到阈值就 flush
                        speech_buf.extend(chunk)  # 收尾静音也带一点上下文，避免截尾音
                        silence_run_ms += FRAME_MS
                        if silence_run_ms >= self._silence_ms:
                            if speech_run_ms >= self._min_speech_ms:
                                self._flush_segment(bytes(speech_buf))
                            # 重置状态机
                            speech_buf.clear()
                            silence_run_ms = 0
                            speech_run_ms = 0
                            in_speech = False

    def _flush_segment(self, pcm: bytes) -> None:
        """把一句 PCM 转 float32 numpy 后送 Whisper，转写文本通过 _emit 推出。"""
        import numpy as np
        arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        try:
            text = self._transcribe_with_filter(arr)
        except Exception as e:
            logger.warning("转写失败: %s", e)
            return
        if text:
            self._emit(text)

    def _transcribe_array(self, audio_f32) -> str:
        if self._model is None:
            return ""
        t0 = time.perf_counter()
        segments, _info = self._model.transcribe(
            audio_f32,
            language=self._language,
            vad_filter=True,   # 二次 VAD，拦截外层 webrtcvad 漏过的噪声
            beam_size=1,       # 直播场景延迟优先；beam_size>1 会显著变慢
        )
        elapsed = time.perf_counter() - t0
        # 计算音频时长
        import numpy as np
        audio_duration = len(audio_f32) / SAMPLE_RATE
        rtf = elapsed / audio_duration if audio_duration > 0 else 0
        # no_speech_prob > 0.7 的片段直接丢弃，防止 Whisper 在静音上幻觉
        texts: list[str] = []
        for seg in segments:
            if getattr(seg, "no_speech_prob", 0.0) > 0.7:
                continue
            texts.append(seg.text)
        result = "".join(texts)
        chars = len(result)
        logger.info(
            "[asr] RTF=%.3f (%.1fx real-time), %.2fs audio → %.2fs, %d chars",
            rtf, 1.0 / rtf if rtf > 0 else 0, audio_duration, elapsed, chars,
        )
        return result

    @staticmethod
    def _resample(data, src_sr: int, dst_sr: int):
        """简单线性重采样。仅用于 transcribe 路径，对 ASR 精度影响可忽略。"""
        import numpy as np
        if src_sr == dst_sr:
            return data
        ratio = dst_sr / src_sr
        n_out = int(round(len(data) * ratio))
        x_old = np.linspace(0, 1, num=len(data), endpoint=False)
        x_new = np.linspace(0, 1, num=n_out, endpoint=False)
        return np.interp(x_new, x_old, data).astype(np.float32, copy=False)
