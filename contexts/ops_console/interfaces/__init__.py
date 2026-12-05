"""ops_console 接口层：路由表、DTO、依赖解析、中间件与错误映射。

A0 只冻结「声明式路由表」的形状（:class:`RouteSpec` + ``ADMIN_ROUTES``），
A1 起逐条登记 ``/api/v1/admin/*`` 路由并挂权限依赖；
元测试将断言 ``app.routes`` 中每个 ``/api/v1/admin/*`` 都在表内且 permission 非空。
"""

from __future__ import annotations

__all__: list[str] = []
