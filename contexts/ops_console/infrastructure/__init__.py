"""ops_console 基础设施层：运维库、迁移、入库锁等适配器。

只依赖 ``domain``（端口与值对象）与 ``config``；**不得** import
``contexts.ops_console.application`` / ``.interfaces``，也**不得** import
``contexts.medical_qa.infrastructure``（跨上下文只允许 medical_qa.domain 与共享契约）。
"""

from __future__ import annotations

__all__: list[str] = []
