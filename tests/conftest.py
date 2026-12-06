"""pytest 夹具：每个测试使用独立临时库。"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.db import get_db  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    db_path = tmp_path / "test.db"
    app = create_app({"TESTING": True, "DB_PATH": str(db_path)})
    app.config["DB_PATH"] = str(db_path)
    yield app


@pytest.fixture()
def db(app):
    with app.app_context():
        conn = get_db()
        yield conn
        # 测试结束统一回滚/关闭由 teardown 处理


@pytest.fixture()
def client(app):
    return app.test_client()


def raw_connect(path: str, timeout: float = 30.0) -> sqlite3.Connection:
    """测试线程用的独立连接（每个线程必须各开一条）。"""
    conn = sqlite3.connect(path, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=%d" % int(timeout * 1000))
    return conn
