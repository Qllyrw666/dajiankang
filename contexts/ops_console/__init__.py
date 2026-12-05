"""管理后台（运维控制台）限界上下文。

依赖方向（不可逆）：``interfaces → application → domain``；``infrastructure → domain``；
``composition`` 可依赖两侧。跨上下文只允许依赖 ``contexts.medical_qa.domain``
与共享契约 ``contexts.medical_qa.interfaces.schemas`` / ``.errors``。

A0 只落地骨架：端口（Protocol）、枚举与最小值对象；用例与路由在 A1~A6 逐阶段填充。
"""

from __future__ import annotations

__all__: list[str] = []
