"""用户权限分级。

直播间用户分四档：admin > guard（舰长/提督/总督统一）> sc > user。

来源：
  - admin：ASR 输入源（主播本人说话）；config 里 ``admin_uids`` 列出的 UID；
    B 站 ``is_admin`` 字段（房管，但通常我们也把房管视为 admin）
  - guard：B 站弹幕 ``privilege_type ∈ {1, 2, 3}``
    （1=总督 2=提督 3=舰长——按用户口径统一视作"舰长"）
  - sc：暂未启用（B 站 SC 走单独的 SuperChatMessage 事件，不进 _on_danmaku；
    本枚举保留 sc 档位，方便后续接 SC 时直接打标）
  - user：其他

优先级用作 LiveSession 输入队列的排序（admin 先于 guard 先于 sc 先于 user）。

开发者身份：
  ``DEVELOPER_NAME`` 是项目开发者的标识名，用于各处统一引用。
  ``is_developer(name)`` 提供大小写不敏感的比较。
"""
from __future__ import annotations

from enum import IntEnum

# 项目开发者标识（与 VTS plugin_developer、persona owner 保持一致）
DEVELOPER_NAME: str = "Xenovox"


def is_developer(name: str) -> bool:
    """检查给定名称是否为开发者（大小写不敏感）。"""
    return name.strip().lower() == DEVELOPER_NAME.lower()


class Role(IntEnum):
    """用户角色。数值越小优先级越高（admin=0 排队最靠前）。"""

    ADMIN = 0
    GUARD = 1
    SC = 2
    USER = 3

    @property
    def label(self) -> str:
        """返回给 LLM prompt 与前端展示的中文名。"""
        return _ROLE_LABELS[self]


_ROLE_LABELS: dict[Role, str] = {
    Role.ADMIN: "管理员",
    Role.GUARD: "舰长",
    Role.SC: "SC",
    Role.USER: "观众",
}


# B 站 privilege_type：1=总督, 2=提督, 3=舰长, 0=普通。三档统一视为 GUARD。
_BILI_PRIVILEGE_TO_ROLE: dict[int, Role] = {
    1: Role.GUARD,
    2: Role.GUARD,
    3: Role.GUARD,
}


def resolve_bili_role(
    uid: int,
    privilege_type: int,
    is_admin: bool,
    admin_uids: set[int],
) -> Role:
    """根据 B 站弹幕原始字段判定角色。

    判定顺序（短路）：
      1. UID 在 admin 集合中 → ADMIN
      2. is_admin（房管）→ ADMIN
      3. privilege_type 1/2/3 → GUARD
      4. 默认 → USER

    ``admin_uids`` 包括用户配置的 UID 以及（如启用 SESSDATA 时）自己的 UID。
    """
    if uid and uid in admin_uids:
        return Role.ADMIN
    if is_admin:
        return Role.ADMIN
    role = _BILI_PRIVILEGE_TO_ROLE.get(int(privilege_type or 0))
    if role is not None:
        return role
    return Role.USER
