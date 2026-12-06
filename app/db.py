"""SQLite 连接与初始化。"""
import os
import sqlite3

from flask import g

DB_PATH = os.environ.get("SCORE_DB", "/data/score.db")
SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "schema.sql")


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        from flask import current_app

        path = current_app.config["DB_PATH"]
        conn = sqlite3.connect(path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        g.db = conn
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(path: str = DB_PATH):
    """建库/升级表结构（幂等）。容器启动入口与测试共用。

    已有的 SQLite 旧库直接打开即可用：建表语句全部 IF NOT EXISTS；
    若库里只有 errata 明细、还没有批次摘要表，则把历史批次按入库顺序
    补登到 errata_batches（计数字段留空，由列表页只针对本页旧批次回填）。
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            conn.executescript(f.read())
        conn.commit()
        from . import services

        services.migrate_legacy_batches(conn)
        conn.commit()
    finally:
        conn.close()


def init_app(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db(app.config["DB_PATH"])
