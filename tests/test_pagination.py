"""批次列表分页、旧库迁移与读写量测试。

覆盖需求：
* 首页按入库顺序从新到旧键集分页，每页最多 20 批；
* 翻页途中提交新批次，继续往更早翻页时旧批次每批只出现一次；
  重新打开首页（不带游标）才能看到新批次；
* 旧 SQLite 库（只有 errata 明细、没有摘要表）打开即用，
  定位本页与统计条数只扫描本页旧批次的明细；
* 新批次计数直接来自摘要表，列表不读它的明细；
* 提交成功摘要与明细一起可查，失败一起撤回；
* 详情页只取本批数据。
"""
import sqlite3

import pytest

from app import services
from app.db import get_db, init_db
from tests.conftest import raw_connect


def _make_batch(db, idx, merged=1, conflict=0):
    """直接走服务层造一个批次（同连接内顺序提交，seq 随入库递增）。"""
    note_no = 100 + idx
    services.upsert_note(db, note_no, 60)
    version = services.issue_part(db, f"part-{idx}", 0)
    entries = [
        {"version": version, "note_no": note_no,
         "new_notated_pitch": 67}  # shift=0 → 折回 67，与现值 60 不同 → merged
        for _ in range(merged)
    ]
    # 冲突条目靠越界制造（折回 999 超出 0-127）
    entries.extend(
        {"version": version, "note_no": note_no, "new_notated_pitch": 999}
        for _ in range(conflict)
    )
    db.commit()  # 先提交建音/发谱的隐式事务，process_errata 内部要 BEGIN IMMEDIATE
    result = services.process_errata(db, entries)
    db.commit()
    return result["batch_id"]


def test_page_size_and_newest_first(app, db):
    ids = [_make_batch(db, i) for i in range(25)]
    # 入库顺序 ids[0] 最旧、ids[-1] 最新
    page1 = services.list_errata_batches_page(db)
    assert len(page1["batches"]) == services.PAGE_SIZE
    assert page1["has_older"] is True
    assert [b["batch_id"] for b in page1["batches"]] == list(reversed(ids[5:25]))
    assert all(b["item_count"] is not None for b in page1["batches"])

    page2 = services.list_errata_batches_page(db, page1["next_before_seq"])
    assert len(page2["batches"]) == 5
    assert page2["has_older"] is False
    assert [b["batch_id"] for b in page2["batches"]] == list(reversed(ids[0:5]))


def test_new_batch_during_paging_never_duplicates_or_moves_old(app, db):
    ids = [_make_batch(db, i) for i in range(45)]  # 三页欠一点：20+20+5
    page1 = services.list_errata_batches_page(db)
    assert len(page1["batches"]) == 20 and page1["has_older"] is True
    page1_ids = [b["batch_id"] for b in page1["batches"]]
    cursor = page1["next_before_seq"]  # 第一页最旧一批的 seq

    # 翻页途中有人提交两个新批次（seq 比所有现有批次都大）
    new1 = _make_batch(db, 100)
    new2 = _make_batch(db, 101)

    # 用旧游标继续往更早翻：新批次不会混进旧页面，第二页内容与无插入时一致
    page2 = services.list_errata_batches_page(db, cursor)
    page2_ids = [b["batch_id"] for b in page2["batches"]]
    assert new1 not in page2_ids and new2 not in page2_ids
    assert page2_ids == list(reversed(ids[5:25]))
    assert len(set(page1_ids) & set(page2_ids)) == 0  # 两页无重复

    # 一路翻到底：原列表每批在整个遍历中只出现一次
    seen: list[str] = []
    cur = None
    while True:
        page = services.list_errata_batches_page(db, cur)
        seen.extend(b["batch_id"] for b in page["batches"])
        if not page["has_older"]:
            break
        cur = page["next_before_seq"]
    assert len(seen) == len(set(seen)) == 47  # 45 旧 + 2 新，无重复无缺失
    assert set(ids).issubset(set(seen)) and {new1, new2}.issubset(set(seen))

    # 重新打开首页（不带游标）立刻看到新批次，且排在最前
    first_ids = [b["batch_id"]
                 for b in services.list_errata_batches_page(db)["batches"]]
    assert first_ids[:2] == [new2, new1]


def test_new_batch_counts_need_no_detail_scan(app, db):
    """新批次计数存摘要表；用 SQLite trace 回调证明列表 SQL 完全不碰明细表。"""
    bid = _make_batch(db, 1, merged=2, conflict=1)

    summary = services.get_batch_summary(db, bid)
    assert (summary["item_count"], summary["merged_count"],
            summary["conflict_count"]) == (3, 2, 1)

    traced: list[str] = []
    db.set_trace_callback(lambda sql: traced.append(sql))
    page = services.list_errata_batches_page(db)
    db.set_trace_callback(None)

    assert page["batches"][0]["batch_id"] == bid
    assert page["batches"][0]["item_count"] == 3
    # 所有列表 SQL 只能引用摘要表；明细表 errata 以单词边界匹配，
    # 避免把 errata_batches 误算进去
    import re
    detail_refs = [s for s in traced if re.search(r"\berrata\b", s)]
    assert detail_refs == [], f"列表查询扫描了明细表: {detail_refs}"
    assert any("errata_batches" in s for s in traced)


def test_legacy_db_opens_and_backfills_only_current_page(app):
    """模拟旧库：手工建旧版表结构并只写 errata 明细，再用新版代码打开。"""
    path = app.config["DB_PATH"]
    legacy = sqlite3.connect(path)
    legacy.executescript(
        """
        DROP TABLE IF EXISTS errata_batches;
        DROP TABLE IF EXISTS errata;
        CREATE TABLE errata (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL, version INTEGER NOT NULL, note_no INTEGER NOT NULL,
            new_notated_pitch INTEGER NOT NULL, folded_pitch INTEGER,
            status TEXT NOT NULL, reason TEXT, created_at TEXT NOT NULL
        );
        CREATE INDEX idx_errata_batch ON errata(batch_id);
        """
    )
    # 25 个历史批次，每批 3 条（2 merged + 1 conflict），明细共 75 行
    for b in range(25):
        bid = f"legacy{b:08d}"
        for k in range(3):
            status = "conflict" if k == 2 else "merged"
            legacy.execute(
                "INSERT INTO errata(batch_id, version, note_no, new_notated_pitch,"
                " folded_pitch, status, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (bid, 1, b, 60, 60, status, "old", f"2026-01-01T00:00:{b:02d}.000"),
            )
    legacy.commit()
    legacy.close()

    # 新版代码打开旧库：幂等建表 + 迁移
    init_db(path)
    conn = raw_connect(path)
    heads = conn.execute(
        "SELECT seq, batch_id, item_count FROM errata_batches ORDER BY seq"
    ).fetchall()
    assert len(heads) == 25
    assert [h["batch_id"] for h in heads][0] == "legacy00000000"  # 顺序随入库
    assert all(h["item_count"] is None for h in heads)  # 迁移不重算条数

    # 首页：只回填本页 20 批 → 明细扫描只覆盖这 20 批的 60 行
    page1 = services.list_errata_batches_page(conn)
    assert len(page1["batches"]) == 20 and page1["has_older"] is True
    assert all(b["item_count"] == 3 for b in page1["batches"])
    assert all(b["merged_count"] == 2 and b["conflict_count"] == 1
               for b in page1["batches"])
    untouched = conn.execute(
        "SELECT COUNT(*) c FROM errata_batches WHERE item_count IS NULL"
    ).fetchone()["c"]
    assert untouched == 5  # 第二页的 5 批明细完全没被扫到

    # 回填已落库：再翻同一页不再扫明细（计数仍在、无需更新）
    again = services.list_errata_batches_page(conn)
    assert all(b["item_count"] == 3 for b in again["batches"])

    # 翻到第二页：只扫这 5 批的 15 行
    page2 = services.list_errata_batches_page(conn, page1["next_before_seq"])
    assert [b["batch_id"] for b in page2["batches"]] == [
        f"legacy{i:08d}" for i in range(4, -1, -1)
    ]
    assert conn.execute(
        "SELECT COUNT(*) c FROM errata_batches WHERE item_count IS NULL"
    ).fetchone()["c"] == 0
    conn.close()


def test_detail_page_reads_only_its_own_batch(app, db):
    ids = [_make_batch(db, i, merged=1, conflict=1) for i in range(5)]
    target = ids[2]
    rows = services.get_batch(db, target)
    summary = services.get_batch_summary(db, target)
    assert {r["batch_id"] for r in rows} == {target}
    assert summary["batch_id"] == target
    assert summary["item_count"] == 2
    assert services.get_batch_summary(db, "nonexistent") is None


def test_failed_submit_rolls_back_summary_and_details(app, db):
    services.upsert_note(db, 1, 60)
    version = services.issue_part(db, "p", 0)
    db.commit()

    class FlakyConn:
        """包装连接：仅在写批次摘要时抛错，其余语句透传。"""

        def __init__(self, real):
            self._real = real

        def execute(self, sql, params=()):
            if "INSERT INTO errata_batches" in sql:
                raise sqlite3.OperationalError("simulated disk failure")
            return self._real.execute(sql, params)

        def commit(self):
            return self._real.commit()

        def rollback(self):
            return self._real.rollback()

        def __getattr__(self, name):
            return getattr(self._real, name)

    flaky = FlakyConn(db)
    with pytest.raises(sqlite3.OperationalError):
        services.process_errata(
            flaky, [{"version": version, "note_no": 1, "new_notated_pitch": 67}]
        )

    # 摘要与明细一起撤回，总谱也未被改写
    assert db.execute("SELECT COUNT(*) c FROM errata_batches").fetchone()["c"] == 0
    assert db.execute("SELECT COUNT(*) c FROM errata").fetchone()["c"] == 0
    assert services.get_note(db, 1)["real_pitch"] == 60
    # 连接仍可正常使用：失败事务已回滚干净
    ok = services.process_errata(
        db, [{"version": version, "note_no": 1, "new_notated_pitch": 67}]
    )
    assert ok["conflict_count"] == 0
    assert db.execute("SELECT COUNT(*) c FROM errata_batches").fetchone()["c"] == 1
    assert services.get_note(db, 1)["real_pitch"] == 67


def test_concurrent_inserts_keep_paging_complete_and_unique(app):
    """8 线程并发提交共 40 个批次：摘要 seq 连续，整库分页遍历无重复无缺失。"""
    import threading

    path = app.config["DB_PATH"]
    init_db(path)
    setup = raw_connect(path)
    services.upsert_note(setup, 1, 60)
    services.issue_part(setup, "p", 0)
    setup.commit()
    setup.close()

    errors: list[Exception] = []

    def worker(worker_id: int):
        try:
            c = raw_connect(path)
            for i in range(5):
                services.process_errata(
                    c, [{"version": 1, "note_no": 1,
                         "new_notated_pitch": 60 + worker_id}]
                )
            c.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors

    check = raw_connect(path)
    assert check.execute(
        "SELECT COUNT(*) c FROM errata_batches").fetchone()["c"] == 40
    seqs = [r["seq"] for r in check.execute(
        "SELECT seq FROM errata_batches ORDER BY seq").fetchall()]
    assert seqs == list(range(1, 41))  # seq 连续无跳号
    # 逐页遍历，每页 20 批
    seen: list[str] = []
    cur = None
    while True:
        page = services.list_errata_batches_page(check, cur)
        assert len(page["batches"]) <= services.PAGE_SIZE
        seen.extend(b["batch_id"] for b in page["batches"])
        if not page["has_older"]:
            break
        cur = page["next_before_seq"]
    assert len(seen) == len(set(seen)) == 40
    check.close()


def test_http_pagination_and_legacy_render(client, app):
    """端到端：HTTP 首页分页链接与旧库批次页面渲染。"""
    with app.app_context():
        db = get_db()
        ids = [_make_batch(db, i) for i in range(23)]
    page = client.get("/").get_data(as_text=True)
    assert "更早的批次" in page
    # 最新一批在首页、最旧一批不在
    assert ids[-1] in page and ids[0] not in page

    # 顺着分页链接走
    resp = client.get("/")
    import re
    m = re.search(r'href="/\?before=(\d+)"', resp.get_data(as_text=True))
    assert m
    page2 = client.get(f"/?before={m.group(1)}").get_data(as_text=True)
    assert ids[0] in page2 and "回最新一页" in page2

    # 详情页只渲染本批
    detail = client.get(f"/errata/{ids[0]}").get_data(as_text=True)
    assert ids[0] in detail and ids[-1] not in detail
