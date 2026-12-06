"""业务规则测试：快照、折回、冲突判定、同批隔离。"""
import pytest

from app import services
from app.db import get_db


def seed_score(db, pitches):
    for note_no, pitch in pitches.items():
        services.upsert_note(db, note_no, pitch)
    db.commit()


def test_issue_snapshot_is_immutable(app, db):
    seed_score(db, {1: 60, 2: 62})
    v1 = services.issue_part(db, "降B单簧管", 2)
    assert v1 == 1
    snap1 = {r["note_no"]: r["notated_pitch"] for r in services.get_snapshot(db, 1)}
    assert snap1 == {1: 62, 2: 64}

    # 发谱后改总谱：旧版快照原样不变
    services.upsert_note(db, 1, 72)
    db.commit()
    snap1_after = {r["note_no"]: r["notated_pitch"] for r in services.get_snapshot(db, 1)}
    assert snap1_after == {1: 62, 2: 64}
    current = services.get_note(db, 1)
    assert current["real_pitch"] == 72


def test_cross_key_merge_success(app, db):
    """同一音在两个不同调分谱上改法不同，但折回实音一致 → 合并写回一次。"""
    seed_score(db, {1: 60, 2: 65})
    services.issue_part(db, "降B单簧管(+2)", 2)    # 版1：音1 记谱 62
    services.issue_part(db, "F圆号(-5)", -5)       # 版2：音1 记谱 55
    db.commit()

    # 改后实音目标 = 67。+2 分谱写 69；-5 分谱写 62
    result = services.process_errata(db, [
        {"version": 1, "note_no": 1, "new_notated_pitch": 69},
        {"version": 2, "note_no": 1, "new_notated_pitch": 62},
    ])
    assert result["conflict_count"] == 0
    assert result["merged_count"] == 2
    assert services.get_note(db, 1)["real_pitch"] == 67
    # 只写回一次：score_edits 里音1 只有初次插入一条（upsert 合并是第二条）
    edits = db.execute(
        "SELECT * FROM score_edits WHERE note_no=1 ORDER BY id"
    ).fetchall()
    assert len(edits) == 2  # 初始录入 + 合并写回
    assert edits[-1]["old_pitch"] == 60 and edits[-1]["new_pitch"] == 67


def test_fold_inconsistent_conflict_and_preserve(app, db):
    seed_score(db, {1: 60})
    services.issue_part(db, "A(+2)", 2)
    services.issue_part(db, "B(-5)", -5)
    db.commit()
    result = services.process_errata(db, [
        {"version": 1, "note_no": 1, "new_notated_pitch": 69},  # 折回 67
        {"version": 2, "note_no": 1, "new_notated_pitch": 63},  # 折回 68
    ])
    assert result["merged_count"] == 0
    assert result["conflict_count"] == 2
    assert services.get_note(db, 1)["real_pitch"] == 60  # 保留现值
    rows = services.get_batch(db, result["batch_id"])
    assert all(r["status"] == "conflict" for r in rows)


def test_score_changed_after_issue_conflict(app, db):
    seed_score(db, {1: 60, 2: 62})
    services.issue_part(db, "降B(+2)", 2)
    db.commit()
    # 发谱后总谱动过音1
    services.upsert_note(db, 1, 61)
    db.commit()
    result = services.process_errata(db, [
        {"version": 1, "note_no": 1, "new_notated_pitch": 69},  # 折回 67
        {"version": 1, "note_no": 2, "new_notated_pitch": 66},  # 折回 64，音2没动过
    ])
    assert result["conflict_count"] == 1
    assert result["merged_count"] == 1
    assert services.get_note(db, 1)["real_pitch"] == 61  # 冲突音保留现值
    assert services.get_note(db, 2)["real_pitch"] == 64  # 同批其他音照常合并


def test_invalid_version_and_missing_note(app, db):
    seed_score(db, {1: 60})
    services.issue_part(db, "降B(+2)", 2)
    db.commit()
    result = services.process_errata(db, [
        {"version": 99, "note_no": 1, "new_notated_pitch": 63},  # 版号不存在
        {"version": 1, "note_no": 7, "new_notated_pitch": 63},   # 快照中无此音
        {"version": 1, "note_no": 1, "new_notated_pitch": 63},   # 正常：折回61
    ])
    assert result["merged_count"] == 1
    assert result["conflict_count"] == 2
    assert services.get_note(db, 1)["real_pitch"] == 61
    reasons = " ".join(c["reason"] for c in result["conflicts"])
    assert "不存在" in reasons and "没有音符" in reasons


def test_out_of_range_folded_pitch(app, db):
    seed_score(db, {1: 5})
    services.issue_part(db, "高音谱(+3)", 3)
    db.commit()
    result = services.process_errata(db, [
        {"version": 1, "note_no": 1, "new_notated_pitch": -1},  # 折回 -4
    ])
    assert result["conflict_count"] == 1
    assert services.get_note(db, 1)["real_pitch"] == 5


def test_no_change_when_folded_equals_current(app, db):
    seed_score(db, {1: 60})
    services.issue_part(db, "降B(+2)", 2)
    db.commit()
    result = services.process_errata(db, [
        # 折回 60，与现值相同
        {"version": 1, "note_no": 1, "new_notated_pitch": 62},
    ])
    assert result["merged_count"] == 1
    edits = db.execute("SELECT COUNT(*) c FROM score_edits").fetchone()["c"]
    assert edits == 1  # 只有初始录入，没有多余写回


def test_empty_batch_rejected(app, db):
    with pytest.raises(services.ValidationError):
        services.process_errata(db, [])


def test_negative_shift_roundtrip(app, db):
    seed_score(db, {1: 60})
    services.issue_part(db, "F圆号(-5)", -5)
    db.commit()
    snap = services.get_snapshot(db, 1)[0]
    assert snap["notated_pitch"] == 55
    result = services.process_errata(db, [
        {"version": 1, "note_no": 1, "new_notated_pitch": 57},
    ])
    assert result["conflict_count"] == 0
    assert services.get_note(db, 1)["real_pitch"] == 62
