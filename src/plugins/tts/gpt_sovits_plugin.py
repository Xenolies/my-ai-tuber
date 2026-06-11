"""GPT-SoVITS TTS 插件（子进程自动管理 + 延迟启动）。

启动时自动在后台拉起 ``api_v2.py`` 子进程，不阻塞主进程启动。
子进程的模型加载进度会输出到日志，首次合成调用时自动等待就绪。

使用方式：
    1. 克隆 GPT-SoVITS：``git clone https://github.com/RVC-Boss/GPT-SoVITS``
    2. 安装 GPT-SoVITS 依赖（可用独立 conda 环境，也可共用）
    3. 在 config.yaml 配置 ``gpt_sovits_root`` 等参数，启动铃可系统即可
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from typing import Iterator

import httpx

from .base import BaseTTS

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 60.0        # HTTP 请求超时
_STARTUP_TIMEOUT = 120.0       # 等待子进程模型加载超时
_HEARTBEAT_INTERVAL = 1.0      # 就绪轮询间隔（秒）
_POLL_START = 5.0              # 首次健康检查延迟（给进程一点启动时间）


class GPTSovitsTTS(BaseTTS):
    """GPT-SoVITS 子进程自管理 TTS 插件。

    插件注册时不阻塞，后台启动 ``api_v2.py`` 子进程。
    第一次合成调用时自动等待子进程就绪，之后正常 HTTP 调用。

    参数：
        gpt_sovits_root:  GPT-SoVITS 仓库根目录（绝对或相对路径）
        tts_config:       tts_infer.yaml 路径（相对 gpt_sovits_root 或绝对路径）
        gpt_weights:      GPT 模型权重路径（覆盖 tts_infer.yaml，可选）
        sovits_weights:   SoVITS 模型权重路径（覆盖 tts_infer.yaml，可选）
        port:             子进程监听端口，默认 9880
        device:           "cuda" / "cpu"
        is_half:          是否使用半精度，默认 True
        ref_audio_path:   参考音频路径
        prompt_text:      参考音频对应文本
        prompt_lang:      参考音频语种，"zh"/"en"/"ja"/"ko"/"yue"
        text_lang:        默认合成语种，"zh"/"en"/"auto"
        top_k:            默认 15
        top_p:            默认 1.0
        temperature:      默认 1.0
        speed_factor:     语速，默认 1.0
        sample_steps:     VITS 采样步数，默认 32
        python_exec:      Python 解释器路径，默认 ``sys.executable``（当前解释器）
        startup_timeout:  等待子进程就绪的超时秒数，默认 120
    """

    name = "tts.gptsovits"

    def __init__(
        self,
        gpt_sovits_root: str = "",
        tts_config: str = "GPT_SoVITS/configs/tts_infer.yaml",
        gpt_weights: str = "",
        sovits_weights: str = "",
        port: int = 9880,
        device: str = "cuda",
        is_half: bool = True,
        ref_audio_path: str = "",
        prompt_text: str = "",
        prompt_lang: str = "zh",
        text_lang: str = "zh",
        top_k: int = 15,
        top_p: float = 1.0,
        temperature: float = 1.0,
        speed_factor: float = 1.0,
        sample_steps: int = 32,
        python_exec: str = "",
        startup_timeout: float = _STARTUP_TIMEOUT,
        name: str | None = None,
    ) -> None:
        super().__init__(name)
        self._gpt_sovits_root = os.path.abspath(gpt_sovits_root) if gpt_sovits_root else ""
        self._tts_config = tts_config
        self._gpt_weights = gpt_weights
        self._sovits_weights = sovits_weights
        self._port = port
        self._device = device
        self._is_half = is_half
        self._ref_audio_path = ref_audio_path
        self._prompt_text = prompt_text
        self._prompt_lang = prompt_lang
        self._text_lang = text_lang
        self._top_k = top_k
        self._top_p = top_p
        self._temperature = temperature
        self._speed_factor = speed_factor
        self._sample_steps = sample_steps
        self._python_exec = python_exec or sys.executable
        self._startup_timeout = startup_timeout

        # 运行时状态
        self._process: subprocess.Popen | None = None
        self._client: httpx.Client | None = None
        self._ready = threading.Event()      # API 就绪时设置
        self._start_failed = threading.Event()  # 启动失败时设置
        self._fail_reason: str = ""
        self._lock = threading.Lock()         # 保护启动过程

    # ── 构建请求 ──────────────────────────────────────────

    def _build_request(self, text: str, **kwargs) -> dict:
        return {
            "text": text,
            "text_lang": kwargs.get("text_lang", self._text_lang),
            "ref_audio_path": kwargs.get("ref_audio_path", self._ref_audio_path),
            "prompt_text": kwargs.get("prompt_text", self._prompt_text),
            "prompt_lang": kwargs.get("prompt_lang", self._prompt_lang),
            "top_k": kwargs.get("top_k", self._top_k),
            "top_p": kwargs.get("top_p", self._top_p),
            "temperature": kwargs.get("temperature", self._temperature),
            "speed_factor": kwargs.get("speed_factor", self._speed_factor),
            "sample_steps": kwargs.get("sample_steps", self._sample_steps),
            "media_type": "wav",
            "streaming_mode": False,
        }

    def _check_response(self, resp: httpx.Response) -> None:
        if resp.status_code != 200:
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text[:200]
            raise RuntimeError(f"GPT-SoVITS 返回 {resp.status_code}: {detail}")

    # ── 子进程管理 ────────────────────────────────────────

    def _log_stderr(self, stream: "subprocess.PIPE") -> None:
        """后台线程：读取子进程 stderr 并转发到 logger。

        GPT-SoVITS 的模型加载进度（"Loading GPT model...",
        "Loading SoVITS model..." 等）通过 stderr 输出，转发到日志
        可以让用户看到启动进度。
        """
        try:
            for line in iter(stream.readline, ""):
                if line:
                    logger.info("[GPT-SoVITS] %s", line.rstrip("\n\r"))
        except ValueError:
            # stream closed
            pass

    def _probe_alive(self, port: int | None = None) -> bool:
        """探测指定端口（或当前 self._port）上是否已有 GPT-SoVITS API 在运行。

        发一个轻量 GET /tts 请求，如果返回 200/400 就说明存活。
        不会修改 self._ready / self._start_failed 等状态。
        """
        port = port or self._port
        if self._client is None:
            self._client = httpx.Client(timeout=httpx.Timeout(5.0))
        try:
            resp = self._client.get(
                f"http://127.0.0.1:{port}/tts",
                params={"text": "。", "text_lang": "zh", "ref_audio_path": "", "prompt_lang": "zh"},
            )
            return resp.status_code in (200, 400)
        except (httpx.ConnectError, httpx.RemoteProtocolError):
            return False

    def _wait_for_ready(self) -> bool:
        """等待子进程 HTTP API 就绪（最多 startup_timeout 秒）。
        此方法会阻塞调用线程。返回 True=就绪，False=超时。
        """
        if self._client is None:
            return False

        deadline = time.monotonic() + self._startup_timeout
        # 给进程一点启动时间再开始轮询
        time.sleep(_POLL_START)
        port = self._port

        while time.monotonic() < deadline:
            try:
                resp = self._client.get(
                    f"http://127.0.0.1:{port}/tts",
                    params={
                        "text": "。",
                        "text_lang": "zh",
                        "ref_audio_path": self._ref_audio_path,
                        "prompt_lang": self._prompt_lang,
                    },
                )
                if resp.status_code in (200, 400):
                    elapsed = self._startup_timeout - (deadline - time.monotonic())
                    logger.info("GPT-SoVITS API 就绪（端口 %d，耗时 %.1fs）",
                                port, elapsed)
                    self._ready.set()
                    return True
            except (httpx.ConnectError, httpx.RemoteProtocolError):
                pass
            self._ready.wait(_HEARTBEAT_INTERVAL)

        elapsed = self._startup_timeout - (deadline - time.monotonic())
        self._fail_reason = f"启动超时（{elapsed:.0f}s），请检查 GPT-SoVITS 路径和模型文件"
        self._start_failed.set()
        logger.error("GPT-SoVITS %s", self._fail_reason)
        return False

    def _start_server(self) -> bool:
        """启动 GPT-SoVITS api_v2.py 子进程（幂等，有锁保护）。

        流程：
          1) 先探测端口上是否已有 GPT-SoVITS 实例（reload 旧进程残留）
             如果有，直接复用，不启动新进程
          2) 否则启动子进程，等待就绪
          3) 如果端口被占用，自动尝试下一个端口

        返回 True=已就绪，False=启动失败。
        """
        with self._lock:
            if self._ready.is_set():
                return True
            if self._start_failed.is_set():
                return False
            if self._process is not None:
                return self._ready.wait(timeout=self._startup_timeout)

            # 先看端口上是不是已经有个活着的 GPT-SoVITS（reload 残留）
            if self._probe_alive(self._port):
                logger.info("检测到已有 GPT-SoVITS 运行在 :%d，直接复用", self._port)
                if self._client is None:
                    self._client = httpx.Client(timeout=httpx.Timeout(_DEFAULT_TIMEOUT))
                self._ready.set()
                return True

            # 验证路径
            if not self._gpt_sovits_root or not os.path.isdir(self._gpt_sovits_root):
                self._fail_reason = f"GPT-SoVITS 目录不存在: {self._gpt_sovits_root}"
                self._start_failed.set()
                logger.error("GPT-SoVITS %s", self._fail_reason)
                return False
            api_script = os.path.join(self._gpt_sovits_root, "api_v2.py")
            if not os.path.isfile(api_script):
                self._fail_reason = f"找不到 api_v2.py: {api_script}"
                self._start_failed.set()
                logger.error("GPT-SoVITS %s", self._fail_reason)
                return False

            # 尝试启动（首次用配置端口，失败则依次尝试后续端口）
            base_port = self._port
            for attempt in range(5):
                port = base_port + attempt
                if self._try_launch(port):
                    if port != base_port:
                        logger.info("GPT-SoVITS 使用端口 %d（配置端口 %d 已被占用）",
                                    port, base_port)
                        self._port = port
                    break
            else:
                self._fail_reason = (
                    f"启动失败（已尝试端口 {base_port}-{base_port + 4}），"
                    f"请检查 GPT-SoVITS 路径和模型文件"
                )
                self._start_failed.set()
                logger.error("GPT-SoVITS %s", self._fail_reason)
                return False

            # 等待就绪
            if self._ready.wait(timeout=self._startup_timeout):
                return True

            self._fail_reason = f"启动超时（{self._startup_timeout:.0f}s）"
            self._start_failed.set()
            logger.error("GPT-SoVITS %s", self._fail_reason)
            return False

    def _try_launch(self, port: int) -> bool:
        """尝试在指定端口启动子进程。返回 True 代表进程已拉起。

        启动后 _wait_for_ready (后台) 会轮询直到就绪。
        """
        cmd = [
            self._python_exec,
            os.path.join(self._gpt_sovits_root, "api_v2.py"),
            "-a", "127.0.0.1",
            "-p", str(port),
        ]
        tts_config_path = self._tts_config
        if not os.path.isabs(tts_config_path):
            tts_config_path = os.path.join(self._gpt_sovits_root, tts_config_path)
        cmd.extend(["-c", tts_config_path])
        if self._gpt_weights:
            cmd.extend(["--gpt_weights", self._gpt_weights])
        if self._sovits_weights:
            cmd.extend(["--sovits_weights", self._sovits_weights])
        if self._device:
            cmd.extend(["--device", self._device])

        logger.info("启动 GPT-SoVITS 子进程 (port=%d)", port)
        logger.info("模型加载需要 10-30s，进度如下...")

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=self._gpt_sovits_root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError:
            self._fail_reason = f"找不到 Python 解释器: {self._python_exec}"
            return False

        # 后台线程读取 stderr 到日志
        threading.Thread(
            target=self._log_stderr,
            args=(proc.stderr,),
            daemon=True,
        ).start()

        if self._client is None:
            self._client = httpx.Client(timeout=httpx.Timeout(_DEFAULT_TIMEOUT))

        self._process = proc
        # 后台线程轮询就绪
        threading.Thread(target=lambda: self._wait_for_ready(), daemon=True).start()
        return True

    def _ensure_server(self) -> None:
        """确保子进程正在运行且 API 就绪。

        每次合成前调用。返回时保证可以发 HTTP 请求。
        抛 RuntimeError 说明无法恢复。
        """
        # 快速路径：已经就绪
        if self._ready.is_set():
            return

        # 快速路径：已经确知失败
        if self._start_failed.is_set():
            raise RuntimeError(f"GPT-SoVITS 不可用: {self._fail_reason}")

        # 启动（带锁）
        ok = self._start_server()
        if not ok:
            raise RuntimeError(f"GPT-SoVITS 启动失败: {self._fail_reason}")

    def _cleanup_process(self) -> None:
        """清理子进程。"""
        if self._process is None:
            return

        proc = self._process
        self._process = None

        # 先尝试优雅关闭
        try:
            if self._client:
                self._client.post(
                    f"http://127.0.0.1:{self._port}/control",
                    json={"command": "exit"},
                    timeout=5,
                )
        except Exception:
            pass

        # 强制终止
        try:
            if proc.poll() is None:
                if sys.platform == "win32":
                    proc.terminate()
                else:
                    os.kill(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass

    # ── BaseTTS 接口 ──────────────────────────────────────

    def synthesize(self, text: str, **kwargs) -> bytes:
        """合成完整音频。首次调用会触发子进程启动。"""
        self._ensure_server()

        body = self._build_request(text, **kwargs)
        logger.debug("GPT-SoVITS 合成: text=%.50s...", text)

        try:
            resp = self._client.post(
                f"http://127.0.0.1:{self._port}/tts",
                json=body,
            )
        except httpx.RequestError as exc:
            # 连接失败 → 重置状态，下次调用自动重启
            self._ready.clear()
            self._process = None
            raise RuntimeError(f"GPT-SoVITS 连接失败: {exc}") from exc

        self._check_response(resp)
        audio = resp.content
        if not audio:
            raise RuntimeError(f"GPT-SoVITS 返回空音频 (text_len={len(text)})")
        return audio

    def synthesize_stream(self, text: str, **kwargs) -> Iterator[tuple[str, bytes]]:
        """流式合成。"""
        self._ensure_server()

        body = self._build_request(text, **kwargs)
        body["streaming_mode"] = 2
        body["media_type"] = "raw"

        try:
            with self._client.stream(
                "POST",
                f"http://127.0.0.1:{self._port}/tts",
                json=body,
            ) as resp:
                self._check_response(resp)
                for chunk in resp.iter_bytes():
                    if chunk:
                        yield "", chunk
        except httpx.RequestError as exc:
            self._ready.clear()
            self._process = None
            raise RuntimeError(f"GPT-SoVITS 流式连接失败: {exc}") from exc

    # ── 生命周期 ──────────────────────────────────────────

    def on_register(self) -> None:
        """插件注册：验证路径，但不阻塞启动。

        子进程将在第一次 ``synthesize`` 调用时延迟启动。
        这样可以避免阻塞整个系统启动流程。
        """
        if not self._gpt_sovits_root:
            logger.warning("GPT-SoVITS 未配置（gpt_sovits_root 为空），"
                           "请设置后调用 POST /config/reload")
            self._start_failed.set()
            self._fail_reason = "gpt_sovits_root 未配置"
            return

        if not os.path.isdir(self._gpt_sovits_root):
            logger.warning("GPT-SoVITS 目录不存在: %s，"
                           "请确认已克隆 https://github.com/RVC-Boss/GPT-SoVITS",
                           self._gpt_sovits_root)
            self._start_failed.set()
            self._fail_reason = f"目录不存在: {self._gpt_sovits_root}"
            return

        api_script = os.path.join(self._gpt_sovits_root, "api_v2.py")
        if not os.path.isfile(api_script):
            logger.warning("找不到 api_v2.py: %s，请确认 GPT-SoVITS 版本≥v2", api_script)
            self._start_failed.set()
            self._fail_reason = f"找不到 api_v2.py: {api_script}"
            return

        logger.info(
            "GPT-SoVITS 已注册（延迟启动模式），"
            "首次合成时将自动启动: %s → 127.0.0.1:%d",
            self._gpt_sovits_root, self._port,
        )

    def on_unregister(self) -> None:
        """关闭子进程和 HTTP 客户端。"""
        self._cleanup_process()
        if self._client is not None:
            self._client.close()
            self._client = None
        self._ready.clear()
        self._start_failed.clear()
        logger.info("GPT-SoVITS 已关闭")
