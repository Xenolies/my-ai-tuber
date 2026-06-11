"""线程安全 JSONL 持久化工具。

非插件；供 MemoryManager 内部使用。
每行一个 JSON 对象，append-only 写入，读取时返回 list[dict]。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

logger = logging.getLogger(__name__)


class JsonlStore:
    """线程安全 JSONL 文件读写。

    支持：
      - ``append(record)`` — 追加一行（自动加锁）
      - ``read_all()`` — 读全部行（带 UTF-8 BOM 容错）
      - ``read_tail(n)`` — 读末尾 N 行
      - ``count()`` — 行数
      - ``clear()`` — 清空文件
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()

    # ---- 写 ----

    def append(self, record: dict) -> None:
        """追加一行 JSON；自动补 id/ts（若未提供）。"""
        import time
        import uuid

        data = dict(record)
        if "id" not in data:
            data["id"] = uuid.uuid4().hex[:12]
        if "ts" not in data:
            data["ts"] = time.time()

        line = json.dumps(data, ensure_ascii=False)
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def append_many(self, records: list[dict]) -> None:
        """批量追加；比逐条 append 少抢锁。"""
        import time
        import uuid

        lines: list[str] = []
        for r in records:
            data = dict(r)
            if "id" not in data:
                data["id"] = uuid.uuid4().hex[:12]
            if "ts" not in data:
                data["ts"] = time.time()
            lines.append(json.dumps(data, ensure_ascii=False))

        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._path, "a", encoding="utf-8") as f:
                for line in lines:
                    f.write(line + "\n")

    # ---- 读 ----

    def _read_lines(self) -> list[str]:
        if not self._path.exists():
            return []
        try:
            raw = self._path.read_bytes()
            # UTF-8 BOM 容错
            if raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
            text = raw.decode("utf-8")
        except Exception as e:
            logger.warning("JsonlStore 读取 %s 失败: %s", self._path, e)
            return []
        return [ln for ln in text.splitlines() if ln.strip()]

    def read_all(self) -> list[dict]:
        lines = self._read_lines()
        results: list[dict] = []
        for i, ln in enumerate(lines):
            try:
                results.append(json.loads(ln))
            except json.JSONDecodeError:
                logger.debug("JsonlStore 跳过损坏行 %s:%d", self._path, i + 1)
        return results

    def read_tail(self, n: int = 20) -> list[dict]:
        lines = self._read_lines()
        results: list[dict] = []
        for ln in lines[-n:]:
            try:
                results.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
        return results

    def count(self) -> int:
        return len(self._read_lines())

    # ---- 原子操作 ----

    def clear(self) -> int:
        """清空文件，返回清除前行数。"""
        with self._lock:
            n = self.count()
            if self._path.exists():
                self._path.unlink()
            return n

    def replace_all(self, records: list[dict]) -> None:
        """原子替换：写临时文件 → rename，避免读到半截内容。"""
        import time
        import uuid

        lines: list[str] = []
        for r in records:
            data = dict(r)
            if "id" not in data:
                data["id"] = uuid.uuid4().hex[:12]
            if "ts" not in data:
                data["ts"] = time.time()
            lines.append(json.dumps(data, ensure_ascii=False))

        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                for line in lines:
                    f.write(line + "\n")
            os.replace(tmp, self._path)

    @property
    def path(self) -> Path:
        return self._path
