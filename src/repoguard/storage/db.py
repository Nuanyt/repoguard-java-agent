"""SQLite 数据库连接与 WAL 初始化（T4-3）。

默认数据库文件位于 ``.repoguard/repoguard.db``（已被 ``.gitignore`` 忽略），
也可通过 ``REPOGUARD_DB_PATH`` 指定。数据库只存报告、finding 证据片段与指标，
不保存完整 diff 或仓库源码。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = ".repoguard/repoguard.db"
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class StorageError(RuntimeError):
    """SQLite 存储初始化或读写失败。"""


def _load_schema() -> str:
    try:
        return SCHEMA_PATH.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - 打包缺失时给出明确错误
        raise StorageError(f"无法读取 SQLite schema 文件: {SCHEMA_PATH}") from exc


class Database:
    """轻量 SQLite 连接工厂。

    文件数据库每次操作使用独立连接（Windows 下不会长期占用数据库文件句柄），
    并启用 WAL、外键与 busy_timeout；``:memory:`` 使用单连接以便测试复用同一内存库。
    """

    def __init__(self, path: str | Path = DEFAULT_DB_PATH) -> None:
        raw = str(path).strip() if path is not None else ""
        if not raw:
            raise StorageError("数据库路径不能为空")
        if "\x00" in raw:
            raise StorageError("数据库路径包含非法控制字符")
        self.path = raw
        self._is_memory = raw == ":memory:"
        self._memory_connection: sqlite3.Connection | None = None
        if not self._is_memory:
            try:
                db_file = Path(raw)
                parent = db_file.parent
                if str(parent) not in ("", "."):
                    parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StorageError(f"无法创建数据库目录: {exc}") from exc
        self.initialize()

    def _new_connection(self) -> sqlite3.Connection:
        try:
            connection = sqlite3.connect(self.path, timeout=5.0)
        except sqlite3.Error as exc:
            raise StorageError(f"无法打开数据库 {self.path}: {exc}") from exc
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        if self._is_memory:
            if self._memory_connection is None:
                self._memory_connection = sqlite3.connect(
                    ":memory:", timeout=5.0, check_same_thread=False
                )
                self._memory_connection.row_factory = sqlite3.Row
                self._memory_connection.execute("PRAGMA foreign_keys = ON")
                self._memory_connection.execute("PRAGMA busy_timeout = 5000")
            yield self._memory_connection
            return
        connection = self._new_connection()
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        schema = _load_schema()
        try:
            with self.connection() as connection:
                if not self._is_memory:
                    connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = NORMAL")
                connection.execute("PRAGMA foreign_keys = ON")
                connection.executescript(schema)
                connection.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"初始化 SQLite 失败: {exc}") from exc

    def ping(self) -> bool:
        try:
            with self.connection() as connection:
                row = connection.execute("SELECT 1 AS ok").fetchone()
                return bool(row is not None and row["ok"] == 1)
        except (sqlite3.Error, StorageError):
            return False

    def close(self) -> None:
        if self._memory_connection is not None:
            try:
                self._memory_connection.close()
            except sqlite3.Error:
                pass
            self._memory_connection = None


__all__ = ["DEFAULT_DB_PATH", "Database", "SCHEMA_PATH", "StorageError"]
