"""弹幕功能测试。

覆盖范围：
  - BilibiliDanmaku（B 站实现）：构造参数解析、admin_uids 集合、未启动状态、
    回调注入与 _emit、stop 幂等
  - core.permission.resolve_bili_role：身份判定
  - LiveSession 端的 _on_danmaku_event：role 转 Role 枚举、优先级、admin 命令分支

设计原则：
  - **不起真的 blivedm 连接**——所有网络/异步层都 mock 掉
  - **不调 LLM/Filter/TTS/VTS**——通过空 PluginManager 或 mock 验证
  - 全部用 unittest（项目现有风格，无 pytest 依赖）

跑法：
    python -m unittest tests.test_danmaku -v
"""
from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from src.core import PluginManager
from src.core.live_session import LiveSession
from src.core.permission import Role, resolve_bili_role
from src.plugins.danmaku.bilibili import BilibiliDanmaku


# ---------------------------------------------------------------------------
# 工具：构造一个可控的最小 LiveSession
# ---------------------------------------------------------------------------

def _build_live() -> LiveSession:
    """构造不依赖任何真实插件的 LiveSession，仅用来测输入分支。"""
    pm = PluginManager()
    return LiveSession(pm, system_prompt="", memory_enabled=False)


# ---------------------------------------------------------------------------
# BilibiliDanmaku 单元测试
# ---------------------------------------------------------------------------

class TestBilibiliDanmakuConstructor(unittest.TestCase):
    """构造期不连网络，只检查参数标准化。"""

    def test_room_id_int_cast(self):
        # str 应被强制转 int，避免外部传入字符串导致比较失败
        d = BilibiliDanmaku(room_id="12345")
        self.assertEqual(d.room_id, 12345)

    def test_admin_uids_int_cast_and_dedup(self):
        # admin_uids 接受任意可迭代；str 应转 int，重复应去重
        d = BilibiliDanmaku(room_id=1, admin_uids=["111", 111, 222, "333"])
        self.assertEqual(d._admin_uids, {111, 222, 333})

    def test_admin_uids_falsy_filtered(self):
        # 0 / None / "" 等"假值"应被过滤（{int(u) for u in ... if u}）
        d = BilibiliDanmaku(room_id=1, admin_uids=[0, None, "", 100])
        self.assertEqual(d._admin_uids, {100})

    def test_default_no_sessdata(self):
        d = BilibiliDanmaku(room_id=1)
        self.assertEqual(d.sessdata, "")
        self.assertFalse(d.status()["authed"])

    def test_status_before_start(self):
        d = BilibiliDanmaku(room_id=42, admin_uids=[10, 20])
        st = d.status()
        self.assertFalse(st["running"])
        self.assertEqual(st["room_id"], 42)
        self.assertEqual(st["admin_uid_count"], 2)
        self.assertFalse(st["authed"])

    def test_name_default(self):
        # name 应该走基类默认（来自类属性 "danmaku.bilibili"）
        d = BilibiliDanmaku(room_id=1)
        self.assertEqual(d.name, "danmaku.bilibili")

    def test_name_override(self):
        # 显式传 name 应覆盖类默认（多实例时区分）
        d = BilibiliDanmaku(room_id=1, name="danmaku.bili_room2")
        self.assertEqual(d.name, "danmaku.bili_room2")


class TestBilibiliDanmakuLifecycle(unittest.TestCase):
    """start/stop 状态机：未启动时 stop 应幂等，不抛。"""

    def test_stop_when_never_started(self):
        d = BilibiliDanmaku(room_id=1)
        d.stop()  # 不应抛
        self.assertFalse(d._running.is_set())
        self.assertIsNone(d._thread)
        self.assertIsNone(d._client)

    def test_stop_idempotent(self):
        d = BilibiliDanmaku(room_id=1)
        d.stop()
        d.stop()  # 第二次也不应抛
        self.assertFalse(d._running.is_set())

    def test_start_when_blivedm_missing_raises(self):
        """blivedm 未安装时，start 应在子线程捕获 ImportError 并通过 err_box 抛出。

        我们直接 mock ``_serve``，让它在 err_box 里塞一个 ImportError，验证
        start 能把它转成 RuntimeError 抛出来（不谎报启动成功）。
        """
        d = BilibiliDanmaku(room_id=1)

        # patch.object(..., new=fn) 替换的是类属性，子线程通过 self._serve(ready, err_box)
        # 调用时仍会绑成 method 并传入 self —— 因此 fake 必须接 (self, ready, err_box)
        async def fake_serve(self, ready, err_box):
            err_box.append(ImportError("no blivedm"))
            ready.set()

        with patch.object(BilibiliDanmaku, "_serve", new=fake_serve):
            with self.assertRaises(RuntimeError) as ctx:
                d.start()
            self.assertIn("启动失败", str(ctx.exception))
        # 状态机应回到"未运行"
        self.assertFalse(d._running.is_set())


class TestBilibiliDanmakuEmit(unittest.TestCase):
    """_emit 路径：把 blivedm message 转成 DanmakuEvent 推给上层回调。"""

    def test_emit_invokes_callback(self):
        d = BilibiliDanmaku(room_id=1)
        received = []
        d.set_callback(lambda ev: received.append(ev))
        d._emit({"user": "u1", "uid": 10, "text": "hi", "role": "user", "raw": {}})
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["text"], "hi")
        self.assertEqual(received[0]["role"], "user")

    def test_emit_no_callback_is_silent(self):
        # 未注入回调时 _emit 应直接 return，不抛
        d = BilibiliDanmaku(room_id=1)
        d._emit({"user": "u", "text": "x"})  # 不应抛

    def test_emit_swallow_callback_exception(self):
        """回调抛异常时不能拖垮 blivedm 后台线程——_emit 必须吞掉。"""
        d = BilibiliDanmaku(room_id=1)

        def boom(ev):
            raise RuntimeError("downstream crashed")

        d.set_callback(boom)
        d._emit({"user": "u", "text": "x"})  # 不应抛

    def test_clear_callback(self):
        d = BilibiliDanmaku(room_id=1)
        received = []
        d.set_callback(lambda ev: received.append(ev))
        d.set_callback(None)
        d._emit({"text": "ignored"})
        self.assertEqual(received, [])


# ---------------------------------------------------------------------------
# resolve_bili_role：角色判定
# ---------------------------------------------------------------------------

class TestResolveBiliRole(unittest.TestCase):
    """admin_uids > is_admin > privilege_type > USER 的判定顺序。"""

    def test_admin_uid_wins(self):
        # 即便没有任何 B 站身份，只要 UID 命中也是 ADMIN
        role = resolve_bili_role(uid=100, privilege_type=0, is_admin=False,
                                  admin_uids={100})
        self.assertEqual(role, Role.ADMIN)

    def test_admin_uid_overrides_guard(self):
        # admin_uids 命中应该比 privilege_type 优先
        role = resolve_bili_role(uid=100, privilege_type=3, is_admin=False,
                                  admin_uids={100})
        self.assertEqual(role, Role.ADMIN)

    def test_is_admin_flag(self):
        # 房管标志为真也是 ADMIN
        role = resolve_bili_role(uid=999, privilege_type=0, is_admin=True,
                                  admin_uids=set())
        self.assertEqual(role, Role.ADMIN)

    def test_guard_levels(self):
        # 总督/提督/舰长统一映射 GUARD
        for pt in (1, 2, 3):
            with self.subTest(privilege_type=pt):
                role = resolve_bili_role(uid=42, privilege_type=pt,
                                          is_admin=False, admin_uids=set())
                self.assertEqual(role, Role.GUARD)

    def test_default_user(self):
        role = resolve_bili_role(uid=42, privilege_type=0, is_admin=False,
                                  admin_uids=set())
        self.assertEqual(role, Role.USER)

    def test_zero_uid_skips_admin_check(self):
        # uid=0（匿名/未登录）即便 admin 集合是 {0} 也不应判 ADMIN
        # 函数实现上 `if uid and uid in admin_uids`，0 短路掉
        role = resolve_bili_role(uid=0, privilege_type=0, is_admin=False,
                                  admin_uids={0})
        self.assertEqual(role, Role.USER)


# ---------------------------------------------------------------------------
# LiveSession 弹幕路径
# ---------------------------------------------------------------------------

class TestLiveSessionDanmakuIngest(unittest.TestCase):
    """_on_danmaku_event → _enqueue：role 转换、优先级、空文本丢弃。"""

    def test_event_enqueued_with_role(self):
        live = _build_live()
        live._on_danmaku_event({
            "user": "u1", "uid": 100, "text": "你好", "role": "user",
        })
        self.assertEqual(live._queue.qsize(), 1)
        priority, item = live._queue.get_nowait()
        self.assertEqual(item["source"], "danmaku")
        self.assertEqual(item["user"], "u1")
        self.assertEqual(item["text"], "你好")
        self.assertEqual(item["role"], "user")
        # 优先级元组 (Role 整数值, seq)
        self.assertEqual(priority[0], int(Role.USER))

    def test_empty_text_dropped(self):
        live = _build_live()
        live._on_danmaku_event({"user": "u1", "text": ""})
        self.assertEqual(live._queue.qsize(), 0)
        # 空文本也不应进 _recent_inputs
        self.assertEqual(len(live._recent_inputs), 0)

    def test_role_defaults_to_user(self):
        live = _build_live()
        live._on_danmaku_event({"user": "u1", "text": "hi"})  # 无 role 字段
        _, item = live._queue.get_nowait()
        self.assertEqual(item["role"], "user")

    def test_unknown_role_falls_back_to_user_priority(self):
        # role 字符串不在 Role 枚举里时（如 "vip"），_enqueue 应 fallback 到 USER 优先级
        live = _build_live()
        live._on_danmaku_event({"user": "u", "text": "x", "role": "vip"})
        priority, _ = live._queue.get_nowait()
        self.assertEqual(priority[0], int(Role.USER))

    def test_admin_jumps_queue(self):
        """admin/guard/user 三条按入队顺序，但 admin 应排到最前。"""
        live = _build_live()
        live._on_danmaku_event({"user": "u_user", "text": "1", "role": "user"})
        live._on_danmaku_event({"user": "u_guard", "text": "2", "role": "guard"})
        live._on_danmaku_event({"user": "u_admin", "text": "3", "role": "admin"})
        # PriorityQueue 出队顺序应该是 admin → guard → user
        first = live._queue.get_nowait()[1]
        second = live._queue.get_nowait()[1]
        third = live._queue.get_nowait()[1]
        self.assertEqual(first["user"], "u_admin")
        self.assertEqual(second["user"], "u_guard")
        self.assertEqual(third["user"], "u_user")

    def test_recent_inputs_recorded(self):
        # _recent_inputs 用于 /live/status 展示，每条进队列前应记一下
        live = _build_live()
        live._on_danmaku_event({"user": "u", "text": "hi"})
        live._on_danmaku_event({"user": "v", "text": "ho"})
        self.assertEqual(len(live._recent_inputs), 2)
        self.assertEqual(live._recent_inputs[-1]["user"], "v")


class TestLiveSessionAdminCommand(unittest.TestCase):
    """admin 发 `/cmd` 应走命令分支，不进 LLM。"""

    def test_admin_clear_history(self):
        live = _build_live()
        # 先塞两条历史
        live._history.append({"role": "user", "content": "old"})
        live._history.append({"role": "assistant", "content": "old reply"})
        live._handle_admin_command(
            "/clear_history",
            {"user": "admin", "role": "admin", "source": "danmaku", "text": "/clear_history"},
        )
        self.assertEqual(len(live._history), 0)

    def test_admin_remember_with_no_memory_is_no_op(self):
        """/remember 在 memory 插件未注册时不应抛——后台线程内静默吞掉错误。"""
        live = _build_live()
        # memory 未注册 + memory_enabled=False，应直接 return（_memory_plugin_name 返回 None）
        live._cmd_remember("用户喜欢猫", {"user": "admin"})
        # 没有显式状态可观察，只要不抛即通过

    def test_admin_unknown_command_is_warned_not_raised(self):
        live = _build_live()
        # 未知命令仅打日志，不应抛
        live._handle_admin_command(
            "/no_such_command_xxx args",
            {"user": "admin", "role": "admin", "source": "danmaku"},
        )

    def test_handler_exception_isolated(self):
        """_cmd_* 抛异常不应让 _handle_admin_command 把异常冒泡到 worker。"""
        live = _build_live()
        live._cmd_boom = MagicMock(side_effect=RuntimeError("boom"))
        live._handle_admin_command(
            "/boom",
            {"user": "admin", "role": "admin", "source": "danmaku"},
        )
        live._cmd_boom.assert_called_once()


class TestLiveSessionDanmakuEndToEnd(unittest.TestCase):
    """模拟"弹幕插件推一条 → LiveSession 入队 → worker 取出"全链路（不调 LLM）。"""

    def test_worker_pulls_danmaku_event(self):
        live = _build_live()
        processed = []
        # 替换 _process_one 为捕获器，避免依赖 LLM/Filter/TTS
        live._process_one = lambda item: processed.append(item)
        # 假装 worker 已经被启动
        live._running.set()
        worker = threading.Thread(target=live._worker_main, daemon=True)
        worker.start()
        try:
            live._on_danmaku_event({"user": "u", "text": "hello", "role": "user"})
            # 给 worker 100ms 取出来
            for _ in range(20):
                if processed:
                    break
                time.sleep(0.01)
            self.assertEqual(len(processed), 1)
            self.assertEqual(processed[0]["text"], "hello")
            self.assertEqual(processed[0]["source"], "danmaku")
        finally:
            live._running.clear()
            # 投哨兵让 worker 退出
            from src.core.live_session import _SHUTDOWN, _SHUTDOWN_PRIORITY
            live._queue.put((_SHUTDOWN_PRIORITY, _SHUTDOWN))
            worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
