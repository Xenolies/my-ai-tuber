"""VTube Studio 公开 API 客户端实现。

VTS 协议：WebSocket（默认 ws://127.0.0.1:8001），所有请求都是 JSON 消息，
带 ``apiName/apiVersion/requestID/messageType/data`` 字段。

设计要点：
  - 后台线程跑独立 event loop（基类 handle 是同步的，必须隔离）
  - 命令通过 queue 投递给后台线程，结果通过 condition 同步回来
  - 自动认证：首次连接会请求 token 并保存到 vts_token.txt，之后用保存的 token
  - 断线自动重连（VTS 重启或网络抖动不会让插件死掉）
"""
from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
from pathlib import Path
from typing import Any

import websockets
from websockets.asyncio.client import ClientConnection

from .base import BaseVTS

logger = logging.getLogger(__name__)

# 认证 token 持久化路径；首次授权后保存，之后免重新点确认。
# 写到项目根 config/ 而不是源码目录——只读安装/打包场景源码目录可能不可写。
# 旧位置（src/plugins/vts/vts_token.txt）也兼容读取，方便平滑迁移。
TOKEN_FILE = (
    Path(__file__).resolve().parent.parent.parent.parent / "config" / "vts_token.txt"
)
_LEGACY_TOKEN_FILE = Path(__file__).resolve().parent / "vts_token.txt"

# 轮询读取的追踪参数清单（VTS 标准命名）；扩展请同步前端展示
TRACKING_PARAMS = [
    "FacePositionX", "FacePositionY", "FacePositionZ",
    "FaceAngleX", "FaceAngleY", "FaceAngleZ",
    "EyeOpenLeft", "EyeOpenRight",
    "EyeLeftX", "EyeLeftY", "EyeRightX", "EyeRightY",
    "MouthSmile", "MouthOpen", "MouthX",
    "Brows", "BrowLeftY", "BrowRightY",
    "TongueOut", "CheekPuff",
]


class VTSPlugin(BaseVTS):
    """默认 VTS 客户端实现。"""

    name = "vts.default"

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8001,
        plugin_name: str = "llm-test311",
        plugin_developer: str = "Xenovox",
        poll_interval: float = 0.05,
        name: str | None = None,
        vtube_config_path: str = "",
    ) -> None:
        super().__init__(name)
        self._host = host
        self._port = port
        self._plugin_name = plugin_name
        self._plugin_developer = plugin_developer
        self._poll_interval = poll_interval
        self.vtube_config_path: str = vtube_config_path

        # 共享状态：追踪参数最新值（读多写少）
        self._latest_params: dict[str, float] = {}
        self._lock = threading.Lock()
        self._connected = threading.Event()
        self._running = False
        self._thread: threading.Thread | None = None

        # 命令通道：调用方 put → 后台线程消费 → put 结果
        self._cmd_queue: queue.Queue = queue.Queue()
        self._cmd_results: dict[str, dict] = {}
        self._cmd_condition = threading.Condition()
        self._cmd_counter = 0
        # 保护 _cmd_counter 与 _req_id 自增；多个调用方并发 send_command 时避免 id 撞车
        self._id_lock = threading.Lock()
        self._req_id = 0

    # ---- 生命周期 ----

    def on_register(self) -> None:
        logger.info("VTS 连接 %s:%s", self._host, self._port)
        # 注册时即拉起后台线程；连接失败会自动重连，不阻塞主流程
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="vts-ws")
        self._thread.start()

    def on_unregister(self) -> None:
        logger.info("VTS 断开连接")
        # 先停掉基类的表情自动解除 timer，避免回调撞到关闭中的连接
        super().on_unregister()
        self._running = False
        self._connected.clear()
        # 唤醒所有等待命令结果的线程，避免进程退出时挂死
        with self._cmd_condition:
            self._cmd_condition.notify_all()

    # ---- 对外 API ----

    def get_current_params(self) -> dict[str, float]:
        """返回最新追踪参数的副本（线程安全）。"""
        with self._lock:
            return dict(self._latest_params)

    def is_connected(self) -> bool:
        return self._connected.is_set()

    def send_command(self, msg_type: str, data: dict) -> dict:
        """发送命令到 VTS WebSocket 并阻塞等待响应。

        机制：把 (cmd_id, msg_type, data) 投入 queue，后台线程从 queue 取出后
        发出 WebSocket 请求，收到响应后写入 _cmd_results 并 notify。本函数
        在 condition 上等待对应 cmd_id 出现，超时 10s。
        """
        with self._id_lock:
            self._cmd_counter += 1
            cmd_id = str(self._cmd_counter)

        self._cmd_queue.put((cmd_id, msg_type, data))

        timeout_sec = 10.0
        with self._cmd_condition:
            import time
            start = time.monotonic()
            while cmd_id not in self._cmd_results:
                wait_for = timeout_sec - (time.monotonic() - start)
                if wait_for <= 0:
                    break
                self._cmd_condition.wait(timeout=wait_for)
            result = self._cmd_results.pop(cmd_id, None)

        if result is None:
            return {"success": False, "error": "命令超时（VTS 未响应）"}
        return result

    # ---- 后台线程 ----

    def _run_loop(self) -> None:
        """专属线程入口；为 VTS WebSocket 准备独立 event loop。"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception:
            pass
        finally:
            loop.close()

    async def _main(self) -> None:
        """重连主循环。任何连接异常都退避 3s 后重试。"""
        while self._running:
            try:
                await self._connect_and_poll()
            except (OSError, websockets.ConnectionClosed, asyncio.TimeoutError):
                self._connected.clear()
                await asyncio.sleep(3)
            except Exception:
                self._connected.clear()
                await asyncio.sleep(3)

    async def _connect_and_poll(self) -> None:
        uri = f"ws://{self._host}:{self._port}"
        async with websockets.connect(uri, ping_interval=10) as ws:
            await self._authenticate(ws)
            self._connected.set()
            await self._main_loop(ws)

    # ---- 主循环（合并轮询 + 命令处理） ----

    async def _main_loop(self, ws: ClientConnection) -> None:
        """单连接内的轮询：先发命令，再拉一轮追踪参数。"""
        while self._running:
            # 1) 先处理待发送的命令（用户发表情切换不能等下一轮轮询）
            await self._process_commands(ws)

            # 2) 轮询追踪参数（给 /vts/stream 用）
            try:
                params = await self._fetch_params(ws)
                if params:
                    with self._lock:
                        self._latest_params = params
            except websockets.ConnectionClosed:
                raise
            except Exception:
                pass

            await asyncio.sleep(self._poll_interval)

    async def _process_commands(self, ws: ClientConnection) -> None:
        """非阻塞排空命令队列，每轮最多处理 10 条避免饿死轮询。"""
        for _ in range(10):
            try:
                cmd_id, msg_type, data = self._cmd_queue.get_nowait()
            except queue.Empty:
                return

            try:
                vts_msg = self._make_msg(msg_type, data)
                await ws.send(json.dumps(vts_msg))
                resp = await self._recv_json(ws, timeout=10)
                with self._cmd_condition:
                    self._cmd_results[cmd_id] = {
                        "success": True,
                        "data": resp.get("data", {}),
                    }
                    self._cmd_condition.notify_all()
            except Exception as e:
                with self._cmd_condition:
                    self._cmd_results[cmd_id] = {
                        "success": False,
                        "error": str(e),
                    }
                    self._cmd_condition.notify_all()

    # ---- 认证 ----

    async def _authenticate(self, ws: ClientConnection) -> None:
        """完整认证流程：尝试已保存 token；失败则向用户请求新 token。

        VTS 端用户首次会看到弹窗"是否允许 llm-test311 控制本模型"，
        授权后返回的 token 写入 TOKEN_FILE，之后启动免授权。
        """
        token = self._load_token()

        if token:
            if await self._try_auth(ws, token):
                return
            # token 失效（用户在 VTS 里手动撤销了），清掉重新申请
            self._save_token("")

        token = await self._request_token(ws)
        if not token:
            raise RuntimeError("VTube Studio 未返回 token（用户可能拒绝了授权）")
        self._save_token(token)
        if not await self._try_auth(ws, token):
            raise RuntimeError("VTube Studio 认证失败")

    async def _request_token(self, ws: ClientConnection) -> str:
        """请求新 token——VTS 会弹窗等用户点确认，最长等 30s。"""
        msg = self._make_msg("AuthenticationTokenRequest", {
            "pluginName": self._plugin_name,
            "pluginDeveloper": self._plugin_developer,
        })
        await ws.send(json.dumps(msg))
        resp = await self._recv_json(ws, timeout=30)
        data = resp.get("data", {})
        return data.get("authenticationToken", "")

    async def _try_auth(self, ws: ClientConnection, token: str) -> bool:
        msg = self._make_msg("AuthenticationRequest", {
            "pluginName": self._plugin_name,
            "pluginDeveloper": self._plugin_developer,
            "authenticationToken": token,
        })
        await ws.send(json.dumps(msg))
        resp = await self._recv_json(ws, timeout=10)
        return resp.get("data", {}).get("authenticated", False)

    # ---- 轮询追踪参数 ----

    async def _fetch_params(self, ws: ClientConnection) -> dict[str, float]:
        """流水线请求所有追踪参数。

        VTS 协议不支持批量 get，但 WebSocket 是全双工的——先一口气发完
        所有请求，再按序收响应，把 19 次往返降到 1 次往返+处理时间。
        """
        names = list(TRACKING_PARAMS)
        if not names:
            return {}

        # 1) 一口气发出所有请求
        for name in names:
            msg = self._make_msg("ParameterValueRequest", {"name": name})
            await ws.send(json.dumps(msg))

        # 2) 按序收响应（VTS 单线程处理，响应顺序 = 请求顺序）
        result: dict[str, float] = {}
        timeout_per = min(5.0, max(1.0, 30.0 / len(names)))  # 每个响应最多等 5s
        for name in names:
            try:
                resp = await self._recv_json(ws, timeout=timeout_per)
                val = resp.get("data", {}).get("value")
                if val is not None:
                    result[name] = float(val)
            except asyncio.TimeoutError:
                # 后续响应放弃本轮（下一轮重试）
                break
        return result

    # ---- 工具方法 ----

    def _make_msg(self, message_type: str, data: dict) -> dict[str, Any]:
        """构造一条标准 VTS 协议消息。requestID 实例内递增，用于响应配对。"""
        with self._id_lock:
            self._req_id += 1
            rid = self._req_id
        return {
            "apiName": "VTubeStudioPublicAPI",
            "apiVersion": "1.0",
            "requestID": str(rid),
            "messageType": message_type,
            "data": data,
        }

    async def _recv_json(self, ws: ClientConnection, timeout: float = 5) -> dict:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return json.loads(raw)

    @staticmethod
    def _load_token() -> str:
        # 先读新位置，缺则回退到旧位置（一次性迁移：读到后立刻写到新位置）
        try:
            return TOKEN_FILE.read_text(encoding="utf-8").strip()
        except (OSError, FileNotFoundError):
            pass
        try:
            legacy = _LEGACY_TOKEN_FILE.read_text(encoding="utf-8").strip()
        except (OSError, FileNotFoundError):
            return ""
        if legacy:
            VTSPlugin._save_token(legacy)
        return legacy

    @staticmethod
    def _save_token(token: str) -> None:
        try:
            TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_FILE.write_text(token, encoding="utf-8")
        except OSError:
            pass
