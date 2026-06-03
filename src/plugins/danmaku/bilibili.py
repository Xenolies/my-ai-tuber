"""B 站直播弹幕源（基于 blivedm）。

blivedm 是 asyncio 库，BasePlugin.handle 是同步的——所以这里在专属线程
里跑独立 event loop，对外暴露同步 start/stop。blivedm 自带断线重连，
不需要在外层补轮询。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Iterable

from ...core.permission import Role, resolve_bili_role
from .base import BaseDanmaku, DanmakuEvent

logger = logging.getLogger(__name__)


class BilibiliDanmaku(BaseDanmaku):
    """B 站直播弹幕源。

    使用：
      - room_id 必填，用 **真实房间号**（直播 URL 末尾的数字），不要用短号
      - sessdata 可选；填了能拿到完整用户信息（UID 等），不填走游客模式
        也能正常拉公开弹幕

    与基类的契约：弹幕通过 ``BaseDanmaku._emit`` 推给 LiveSession 注入的回调。
    """

    name = "danmaku.bilibili"

    def __init__(
        self,
        room_id: int,
        sessdata: str = "",
        admin_uids: Iterable[int] | None = None,
        name: str | None = None,
    ) -> None:
        super().__init__(name)
        self.room_id = int(room_id)
        self.sessdata = sessdata or ""
        # 用户配置的 admin UID；启动后如果用 SESSDATA 拿到自己 UID 也会加进来。
        # 用 set 加速查询，int 化避免配置写成字符串导致比较失败。
        self._admin_uids: set[int] = {int(u) for u in (admin_uids or []) if u}

        # 后台 event loop & 客户端句柄；start 后填，stop 后清
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._running = threading.Event()

    def on_unregister(self) -> None:
        # 进程退出/重新装配时确保不留下 event loop 后台线程
        self.stop()

    def status(self) -> dict[str, Any]:
        return {
            "running": self._running.is_set(),
            "room_id": self.room_id,
            "authed": bool(self.sessdata),
            "admin_uid_count": len(self._admin_uids),
        }

    def start(self) -> None:
        logger.info("连接 B 站直播间: room_id=%s", self.room_id)
        """同步启动：创建子线程跑独立 loop；通过 ready event 等到连接建立或失败。

        如果连接阶段抛异常（房间号错、无网络），会从子线程通过 err_box 透传
        到主线程并 raise，避免谎报启动成功。
        """
        if self._running.is_set():
            return

        ready = threading.Event()
        err_box: list[BaseException] = []

        def thread_main() -> None:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(self._serve(ready, err_box))
            finally:
                # 保险：清理悬挂的 async generator，避免 "Task was destroyed" 噪声
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:
                    pass
                loop.close()
                self._loop = None
                self._running.clear()

        self._thread = threading.Thread(
            target=thread_main, name="danmaku-bilibili", daemon=True
        )
        self._thread.start()
        # 最多等 10s——blivedm 内部会握手鉴权，慢一点正常
        ready.wait(timeout=10)
        if err_box:
            raise RuntimeError(f"B 站弹幕启动失败: {err_box[0]}") from err_box[0]

    def stop(self) -> None:
        """同步停止：跨线程调度 client.stop_and_close()，然后 join 子线程。

        可重复调用：未启动或已停止时直接 return，避免 NPE。
        """
        # 已经处于未运行状态（含 start 抛异常导致 _running 未置位的边界场景），直接退出
        if not self._running.is_set():
            # 但仍要尝试 join 子线程，避免 start 失败但线程半残留
            if self._thread is not None:
                try:
                    self._thread.join(timeout=5)
                except Exception:
                    pass
                self._thread = None
            self._client = None
            return

        loop = self._loop
        client = self._client
        if loop is None or client is None:
            self._running.clear()
            return

        async def _shutdown() -> None:
            try:
                client.stop()
                await client.stop_and_close()
            except Exception:
                pass

        try:
            # 必须用 run_coroutine_threadsafe 而非 asyncio.run——
            # blivedm 的资源（aiohttp session）绑定在子线程的 loop 上
            fut = asyncio.run_coroutine_threadsafe(_shutdown(), loop)
            fut.result(timeout=5)
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None
        self._client = None
        self._running.clear()

    async def _fetch_self_uid_and_register(self, session: Any) -> None:
        """走 B 站 nav 接口拿自己的 UID（mid），加进 admin 集合。

        ``api.bilibili.com/x/web-interface/nav`` 在登录态下返回 ``data.mid``。
        加进 ``self._admin_uids`` 后，本人在弹幕里说话会被识别为 admin。
        """
        import aiohttp
        async with session.get(
            "https://api.bilibili.com/x/web-interface/nav",
            timeout=aiohttp.ClientTimeout(total=5),
        ) as resp:
            payload = await resp.json(content_type=None)
        data = (payload or {}).get("data") or {}
        mid = int(data.get("mid") or 0)
        if mid <= 0:
            logger.info("nav 接口未返回 mid（可能未登录或 SESSDATA 失效）")
            return
        self._admin_uids.add(mid)
        logger.info("自身 UID %d 已加入 admin 集合", mid)

    async def _serve(self, ready: threading.Event, err_box: list[BaseException]) -> None:
        """子线程主协程：建客户端、注册 handler、阻塞 join 直到断开。"""
        # 延迟 import：让缺 blivedm 的环境也能 import 本模块（启动直播时再报错）
        try:
            import blivedm
            from blivedm.models import web as web_models
        except ImportError as e:
            err_box.append(e)
            ready.set()
            return

        plugin_self = self

        class _Handler(blivedm.BaseHandler):
            def _on_danmaku(self, client, message: "web_models.DanmakuMessage") -> None:
                # 把 blivedm 的 message 转成统一 DanmakuEvent 结构后投递。
                # role 在这里就打好，下游（LiveSession）无需关心 B 站字段。
                uid = int(getattr(message, "uid", 0) or 0)
                role = resolve_bili_role(
                    uid=uid,
                    privilege_type=int(getattr(message, "privilege_type", 0) or 0),
                    is_admin=bool(getattr(message, "admin", 0)),
                    admin_uids=plugin_self._admin_uids,
                )
                event: DanmakuEvent = {
                    "user": message.uname,
                    "uid": uid,
                    "text": message.msg,
                    "role": role.name.lower(),
                    "raw": {},
                }
                plugin_self._emit(event)

        # 可选：用 SESSDATA 构造带登录态的 aiohttp session
        session = None
        if self.sessdata:
            try:
                import aiohttp
                from http.cookies import SimpleCookie

                cookies = SimpleCookie()
                cookies["SESSDATA"] = self.sessdata
                cookies["SESSDATA"]["domain"] = "bilibili.com"
                session = aiohttp.ClientSession()
                session.cookie_jar.update_cookies(cookies)
            except Exception as e:
                # 登录态构造失败不致命，降级游客继续
                logger.warning("加载 SESSDATA 失败，降级游客模式: %s", e)
                session = None

        # 用登录态拿自己的 UID 并加入 admin 集合（"靠 SESSDATA 自动识别自己"）。
        # 失败不致命，只是少一个 admin 来源；走 nav 接口，无 mid 就放弃。
        if session is not None:
            try:
                await self._fetch_self_uid_and_register(session)
            except Exception as e:
                logger.warning("通过 SESSDATA 获取自身 UID 失败，跳过自动 admin 注册: %s", e)

        try:
            client = blivedm.BLiveClient(self.room_id, session=session)
            client.set_handler(_Handler())
            self._client = client
            client.start()
            self._running.set()
            ready.set()
            # join 阻塞直到客户端被 stop_and_close
            await client.join()
        except BaseException as e:
            err_box.append(e)
            ready.set()
        finally:
            # 保证资源释放：客户端 + aiohttp session
            try:
                if self._client is not None:
                    await self._client.stop_and_close()
            except Exception:
                pass
            if session is not None:
                try:
                    await session.close()
                except Exception:
                    pass
            self._running.clear()
