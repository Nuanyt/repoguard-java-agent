"""T4-2 FastAPI 服务层：路由、请求校验、内存会话存储与统一错误响应。

当前阶段（T4-2）用线程安全的内存 store 支撑 ``GET /review/{id}`` 回查，
不存全量源码；SQLite 持久化在 T4-3 接入。
"""

from .app import ApiError, create_app
from .config import ApiSettings, ApiSettingsError, is_loopback_host, load_api_settings
from .schemas import ReviewRequest
from .store import InMemoryReviewStore

__all__ = [
    "ApiError",
    "ApiSettings",
    "ApiSettingsError",
    "InMemoryReviewStore",
    "ReviewRequest",
    "create_app",
    "is_loopback_host",
    "load_api_settings",
]
