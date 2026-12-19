"""当前操作人（V7 3.4、FR-50）。

目标机全科共用一个 Windows 账号，Windows 用户名无法区分操作人员，所以软件启动时从人员名册中选择当前操作人。
这不是账号体系：不设密码、不做权限控制，只为留痕和打印件署名。日志、留痕里同时记录操作人快照和 Windows 用户名。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from chartproof.util import windows_user


@dataclass(frozen=True)
class Operator:
    name: str
    staff_id: int | None = None
    staff_no: str = ""
    role: str = ""
    windows_user: str = field(default_factory=windows_user)
    temporary: bool = False  # 名册为空时临时输入的姓名，提示补充名册

    @property
    def is_set(self) -> bool:
        return bool(self.name.strip())

    def snapshot(self) -> dict[str, Any]:
        """写入日志与留痕的操作人信息（不含密钥、患者标识）。"""
        data = asdict(self)
        return {k: v for k, v in data.items() if v not in (None, "")}


UNSET = Operator(name="")

__all__ = ["Operator", "UNSET"]
