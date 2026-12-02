"""全局配置包：唯一从 .env 读取敏感信息的边界。"""

from .settings import PROJECT_ROOT, Settings, get_settings

__all__ = ["PROJECT_ROOT", "Settings", "get_settings"]
