"""SQLite / SQLAlchemy 会话管理、URL 去重哈希与水位线辅助工具。"""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Base, RawNotice, SourceState, utcnow


def normalize_url(url: str) -> str:
    """对 URL 做轻量归一化（去除首尾空白、锚点 fragment、规范协议与域名大小写）。"""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def compute_url_hash(url: str) -> str:
    """计算归一化 URL 的 SHA-256 唯一去重哈希。"""
    normalized = normalize_url(url)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def parse_datetime_soft(value: str | None) -> datetime | None:
    """尽力解析常见中文/ISO 日期时间字符串，失败返回 None。"""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    normalized = (
        text.replace("年", "-")
        .replace("月", "-")
        .replace("日", "")
        .replace("/", "-")
        .replace(".", "-")
    )
    formats = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d",
    )
    candidate = normalized[:19]
    for fmt in formats:
        try:
            return datetime.strptime(candidate[: len(fmt) + 2].strip(), fmt)
        except ValueError:
            continue
    # 尝试仅提取前 10 位 YYYY-MM-DD
    parts = normalized.split(" ")[0].split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        try:
            return datetime(int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            return None
    return None


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///") and not database_url.startswith("sqlite:///:memory:"):
        db_path = Path(database_url[len("sqlite:///") :])
        db_path.parent.mkdir(parents=True, exist_ok=True)


def _configure_sqlite_pragmas(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_conn, _connection_record):  # type: ignore[no-untyped-def]
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


class DatabaseManager:
    """封装 SQLAlchemy Engine、Session 工厂及常用状态查询方法。"""

    def __init__(self, database_url: str = "sqlite:///data/notices.db") -> None:
        self.database_url = database_url
        _ensure_sqlite_parent_dir(database_url)
        connect_args = (
            {"check_same_thread": False, "timeout": 30}
            if database_url.startswith("sqlite")
            else {}
        )
        self.engine = create_engine(
            database_url,
            future=True,
            echo=False,
            connect_args=connect_args,
        )
        if database_url.startswith("sqlite"):
            _configure_sqlite_pragmas(self.engine)
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )

    def init_db(self) -> None:
        """初始化所有数据表，并对已有 SQLite 表执行无损自动补列迁移。"""
        Base.metadata.create_all(bind=self.engine)
        if self.database_url.startswith("sqlite"):
            self._auto_migrate_sqlite_columns()

    def _auto_migrate_sqlite_columns(self) -> None:
        """基于 PRAGMA table_info 为旧版本 SQLite 无损补齐新增字段。"""
        migrations: dict[str, list[tuple[str, str]]] = {
            "event_groups": [
                ("start_at", "DATETIME"),
                ("start_at_text", "VARCHAR(64)"),
            ],
            "curated_notices": [
                ("start_at", "DATETIME"),
                ("start_at_text", "VARCHAR(64)"),
                ("custom_start_at", "DATETIME"),
                ("custom_deadline_at", "DATETIME"),
                ("user_note", "TEXT"),
                ("is_dismissed", "INTEGER NOT NULL DEFAULT 0"),
                ("deadline_reminded_at", "DATETIME"),
                ("keyword_push_sent_at", "DATETIME"),
                ("web_alert_acked_hash", "VARCHAR(64)"),
            ],
        }
        with self.engine.begin() as conn:
            for table_name, columns in migrations.items():
                rows = conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
                existing_cols = {row[1] for row in rows}
                for col_name, col_type in columns:
                    if col_name not in existing_cols:
                        conn.execute(
                            text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}")
                        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        """事务上下文管理器。"""
        db = self.SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def get_existing_url_hashes(self, source_id: str | None = None) -> set[str]:
        """读取已入库的 URL 哈希集合，用于水位线增量回溯判定。"""
        if not inspect(self.engine).has_table(RawNotice.__tablename__):
            return set()
        with self.session() as db:
            stmt = select(RawNotice.url_hash)
            if source_id:
                stmt = stmt.where(RawNotice.source_id == source_id)
            return set(db.scalars(stmt).all())

    def update_source_state(
        self,
        source_id: str,
        source_name: str,
        status: str,
        *,
        watermark_url: str | None = None,
        watermark_published_at: str | None = None,
        error_message: str | None = None,
        fetched_delta: int = 0,
    ) -> SourceState:
        """更新或创建信源同步水位线状态。"""
        now = utcnow()
        with self.session() as db:
            state = db.get(SourceState, source_id)
            if state is None:
                state = SourceState(
                    source_id=source_id,
                    source_name=source_name,
                    total_fetched=0,
                )
                db.add(state)
            state.source_name = source_name
            state.last_sync_at = now
            state.last_status = status
            state.last_error = error_message
            state.total_fetched = (state.total_fetched or 0) + max(0, fetched_delta)
            if status == "ok":
                state.last_success_at = now
                if watermark_url:
                    state.watermark_url = watermark_url
                if watermark_published_at:
                    state.watermark_published_at = watermark_published_at
            state.updated_at = now
            db.flush()
            return state
