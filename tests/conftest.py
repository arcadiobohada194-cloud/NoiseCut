"""Pytest 共享夹具与测试路径配置。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config_loader import AppConfig, load_config
from app.db.session import DatabaseManager


@pytest.fixture()
def app_config() -> AppConfig:
    return load_config(project_root=PROJECT_ROOT)


@pytest.fixture()
def temp_db(tmp_path: Path) -> DatabaseManager:
    db_file = tmp_path / "test_notices.db"
    db = DatabaseManager(f"sqlite:///{db_file.as_posix()}")
    db.init_db()
    return db
