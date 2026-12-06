"""并发测试：多线程同时改音 / 同时提交勘误批次。

SQLite WAL + BEGIN IMMEDIATE 下写事务串行执行；
本测试验证不丢更新、不产生重复写回、冲突判定正确。
"""
import os
import threading

from app import services
from app.db import init_db
from tests.conftest import raw_connect


def _path(app):
    return app.config["DB_PATH"]


def test_concurrent_score_edits_no_lost_update(app):
    """10 个线程各开连接，对同一个音反复写入不同值，最终值必须是某次完整写入。"""
    path = _path(app)
    init_db(path)
    conn = raw_connect(path)
    services.upsert_note(conn, 1, 0)
    conn.commit()
    conn.close()

    errors = []

    def worker(worker_id: int):
        try:
            c = raw_connect(path)
            for i in range(5):
                try:
                    c.execute("BEGIN IMMEDIATE")
                    cur = services.get_note(c, 1)["real_pitch"]
                    services.upsert_note(c, 1, cur + 1)
                    c.commit()
                except Exception:
                    c.rollback()
                    raise
            c.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    check = raw_connect(path)
    assert services.get_note(check, 1)["real_pitch"] == 50  # 10×5 次 +1 全部生效
    edit_count = check.execute(
        "SELECT COUNT(*) c FROM score_edits WHERE note_no=1"
    ).fetchone()["c"]
    assert edit_count == 51  # 初始化 1 次 + 50 次自增，无丢更新
    check.close()


def test_concurrent_errata_batches_serialize(app):
    """三个独立请求并发（各开连接、各自拿写锁）：

    * 干净勘误：折回 67，若期间总谱未动则合并；
    * 干扰编辑：把音1 改成 90；
    * 干扰勘误：与编辑同内容的勘误，必然因“发谱后动过”而冲突。
    任何调度下都不允许出现“先合并后被覆盖”的丢失判定。
    """
    path = _path(app)
    init_db(path)
    conn = raw_connect(path)
    services.upsert_note(conn, 1, 60)
    services.issue_part(conn, "降B(+2)", 2)
    conn.commit()
    conn.close()

    outcomes = []
    edit_done = threading.Event()
    barrier = threading.Barrier(2)  # 两个勘误批次同时起跑，随机抢锁

    def clean_batch():
        edit_done.wait()
        barrier.wait()
        c = raw_connect(path)
        try:
            r = services.process_errata(
                c, [{"version": 1, "note_no": 1, "new_notated_pitch": 69}]
            )
            outcomes.append(("clean", r["merged_count"], r["conflict_count"]))
        finally:
            c.close()

    def interfering_edit():
        # 先拿写锁并完成 60→90，再放行勘误，保证干扰勘误一定在编辑之后
        c = raw_connect(path)
        try:
            c.execute("BEGIN IMMEDIATE")
            services.upsert_note(c, 1, 90)
            c.commit()
        finally:
            c.close()
            edit_done.set()

    def interfering_batch():
        edit_done.wait()
        barrier.wait()
        c = raw_connect(path)
        try:
            r = services.process_errata(
                c, [{"version": 1, "note_no": 1, "new_notated_pitch": 69}]
            )
            outcomes.append(("interfere", r["merged_count"], r["conflict_count"]))
        finally:
            c.close()

    threads = [
        threading.Thread(target=clean_batch),
        threading.Thread(target=interfering_edit),
        threading.Thread(target=interfering_batch),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    check = raw_connect(path)
    final_pitch = services.get_note(check, 1)["real_pitch"]
    kinds = {o[0] for o in outcomes}
    assert kinds == {"clean", "interfere"}
    by_kind = {o[0]: o[1:] for o in outcomes}
    # 干扰编辑(60→90)先于两个勘误提交；两批都必须检测到“发谱后动过”而冲突
    assert final_pitch == 90
    assert by_kind == {"clean": (0, 1), "interfere": (0, 1)}
    # 审计链完整：初始 60 → 90，勘误没有产生任何写回
    edits = check.execute(
        "SELECT old_pitch, new_pitch FROM score_edits WHERE note_no=1 ORDER BY id"
    ).fetchall()
    assert [(e["old_pitch"], e["new_pitch"]) for e in edits] == [(None, 60), (60, 90)]
    check.close()


def test_merge_then_late_edit_is_not_overwritten(app):
    """反向调度：勘误先合并(60→67)，之后的干扰编辑才提交(67→90)，
    随后同内容勘误必须判冲突；合并结果与审计链都完整。"""
    path = _path(app)
    init_db(path)
    conn = raw_connect(path)
    services.upsert_note(conn, 1, 60)
    services.issue_part(conn, "降B(+2)", 2)
    conn.commit()
    conn.close()

    # 1) 勘误先完成
    c1 = raw_connect(path)
    first = services.process_errata(
        c1, [{"version": 1, "note_no": 1, "new_notated_pitch": 69}]
    )
    c1.close()
    assert first["merged_count"] == 1
    assert services.get_note(raw_connect(path), 1)["real_pitch"] == 67

    # 2) 干扰编辑后到
    c2 = raw_connect(path)
    c2.execute("BEGIN IMMEDIATE")
    services.upsert_note(c2, 1, 90)
    c2.commit()
    c2.close()

    # 3) 同内容勘误再到：发谱后已动过 → 冲突，保留 90
    c3 = raw_connect(path)
    second = services.process_errata(
        c3, [{"version": 1, "note_no": 1, "new_notated_pitch": 69}]
    )
    c3.close()
    assert second["merged_count"] == 0 and second["conflict_count"] == 1

    check = raw_connect(path)
    assert services.get_note(check, 1)["real_pitch"] == 90
    edits = check.execute(
        "SELECT old_pitch, new_pitch FROM score_edits WHERE note_no=1 ORDER BY id"
    ).fetchall()
    assert [(e["old_pitch"], e["new_pitch"]) for e in edits] == [
        (None, 60), (60, 67), (67, 90)
    ]
    check.close()


def test_concurrent_batches_same_target_merge_once(app):
    """两个并发批次对同一音提交相同折回值，只允许一次实际写回。"""
    path = _path(app)
    init_db(path)
    conn = raw_connect(path)
    services.upsert_note(conn, 1, 60)
    services.issue_part(conn, "降B(+2)", 2)
    conn.commit()
    conn.close()

    def worker(out):
        c = raw_connect(path)
        try:
            r = services.process_errata(
                c, [{"version": 1, "note_no": 1, "new_notated_pitch": 69}]
            )  # 折回 67
            out.append(r["merged_count"])
        finally:
            c.close()

    out1, out2 = [], []
    t1 = threading.Thread(target=worker, args=(out1,))
    t2 = threading.Thread(target=worker, args=(out2,))
    t1.start(); t2.start(); t1.join(); t2.join()

    check = raw_connect(path)
    assert services.get_note(check, 1)["real_pitch"] == 67
    # 第二个批次到达时现值已是 67 → 记为 merged（无变化），不会产生第二条更新审计
    updates = check.execute(
        "SELECT COUNT(*) c FROM score_edits WHERE note_no=1 AND old_pitch IS NOT NULL"
    ).fetchone()["c"]
    assert updates == 1
    check.close()
