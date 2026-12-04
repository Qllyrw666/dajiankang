"""检索预算截止时间（应用层内部工具，零外部依赖）。

设计要点（v5 批次 0）：
- 整个问答只创建**一个** deadline，向下贯穿图谱子图、文献、二次检索；
- 截止时间以 ``time.monotonic()`` 绝对秒表示，与端口签名里的 ``deadline_at: float``
  一一对应，端口层不 import 本模块（避免 domain 依赖 application）；
- ``at <= 0`` 表示"不限"：单测与不需要预算的调用方传默认值即可；
- 超时的语义是**返回已得证据**，不是抛异常、也不是记降级原因（否则用户会看到
  "部分服务不可用"）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

__all__ = ["Deadline", "UNLIMITED"]

#: 端口层约定：deadline_at <= 0 表示不限制
UNLIMITED = 0.0


@dataclass(frozen=True)
class Deadline:
    """单调时钟截止点；不可变，可安全在闭包与线程间传递。"""

    at: float = UNLIMITED

    @classmethod
    def after(cls, seconds: float) -> "Deadline":
        """从现在起 ``seconds`` 秒后截止；``seconds <= 0`` 表示不限。"""
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            value = 0.0
        if value <= 0:
            return cls()
        return cls(at=time.monotonic() + value)

    @property
    def unlimited(self) -> bool:
        return self.at <= 0

    def expired(self) -> bool:
        return (not self.unlimited) and time.monotonic() >= self.at

    def remaining(self) -> float:
        """剩余秒数；不限时返回 ``float('inf')``（调用方可直接比较）。"""
        if self.unlimited:
            return float("inf")
        return max(0.0, self.at - time.monotonic())

    @property
    def at_value(self) -> float:
        """端口层参数值（``deadline_at``）。"""
        return 0.0 if self.unlimited else self.at

    @staticmethod
    def from_value(deadline_at: float) -> "Deadline":
        try:
            value = float(deadline_at)
        except (TypeError, ValueError):
            value = 0.0
        return Deadline() if value <= 0 else Deadline(at=value)
