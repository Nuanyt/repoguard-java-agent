"""T4-2/T4-3 FastAPI 服务层：路由、请求校验、SQLite 报告持久化与统一错误响应。

默认使用 SQLite（WAL）保存 ReviewReport、finding 证据片段与指标，
不保存完整 diff 或源码快照；同时保留轻量内存 store 供测试或注入使用。
"""

from .app import ApiError, create_app
from .config import ApiSettings, ApiSettingsError, is_loopback_host, load_api_settings
from .schemas import FeedbackRequest, ReviewRequest
from .store import InMemoryReviewStore, SqliteReviewStore

__all__ = [
    "ApiError",
    "ApiSettings",
    "ApiSettingsError",
    "FeedbackRequest",
    "InMemoryReviewStore",
    "ReviewRequest",
    "SqliteReviewStore",
    "create_app",
    "is_loopback_host",
    "load_api_settings",
]
