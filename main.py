"""FastAPI 应用入口（S6 起由 ``interfaces`` 层的应用工厂提供实现）。

- ``POST /api/v1/ask``：问答接口（14.13）
- ``GET  /api/v1/health``：依赖健康检查（FR-030 / 14.14）
- ``GET  /health``：轻量存活探针（S0 契约保留，不查依赖）
- 全局异常映射、统一错误体、轻量限流见 ``contexts.medical_qa.interfaces``

保留模块级 ``create_app`` / ``app`` 名称，供 ``uvicorn main:app`` 与既有
S0 基线测试使用；真实装配在首次需要问答服务时才发生（懒装配）。
"""

from __future__ import annotations

import sys

# 本机装了多个 Python（py 默认指向 3.14），而项目依赖只装在 3.12（torch / pymilvus /
# pydantic-settings 等尚无 3.14 轮子）。用错解释器只会在 import 阶段抛
# ModuleNotFoundError，信息很不直观，这里先给出可执行的修复指引。
if sys.version_info[:2] != (3, 12):
    raise SystemExit(
        f"当前解释器是 Python {sys.version_info.major}.{sys.version_info.minor}，"
        "本项目依赖仅安装在 Python 3.12。\n"
        "请改用以下任一方式启动：\n"
        "  1) py -3.12 main.py\n"
        "  2) .venv\\Scripts\\python.exe main.py\n"
        "  3) 在 IDE 中把解释器切换为项目下的 .venv\\Scripts\\python.exe"
    )

from fastapi import FastAPI

from contexts.medical_qa.interfaces.app import create_app

__all__ = ["create_app", "app"]

app: FastAPI = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
