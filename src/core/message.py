from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Message:
    type: str
    payload: Any = None
    source: str = ""
    target: str = ""
    meta: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ts: float = field(default_factory=time.time)

    def reply(self, type_: str, payload: Any = None, **meta) -> "Message":
        return Message(
            type=type_,
            payload=payload,
            source=self.target,
            target=self.source,
            meta={**self.meta, **meta},
        )
