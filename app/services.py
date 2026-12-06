"""核心业务逻辑：总谱维护、发谱快照、勘误批量折回与合并。

约定
----
* 音高一律用 MIDI 半音整数（0-127，60 = 中央 C）。
* 移调半音差 shift = 记谱音 - 实音，可正可负：
  记谱音 = 实音 + shift；勘误折回实音 = 改后记谱音 - shift。
* 每次发谱对整份总谱做快照，旧版永远按号查看原样。
* score_edits 记录总谱每一次实音变更，用于判定“发谱后该音有没有被动过”。
"""
from __future__ import annotations

import sqlite3
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any


class ValidationError(ValueError):
    """表单级别的输入错误（整批无法解析时使用）。"""


def utcnow() -> str:
    """带毫秒的 UTC ISO8601，定长可直接做字符串比较。"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ---------------------------------------------------------------- 总谱

def list_notes(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT note_no, real_pitch, updated_at FROM notes ORDER BY note_no"
    ).fetchall()


def get_note(db: sqlite3.Connection, note_no: int) -> sqlite3.Row | None:
    return db.execute(
        "SELECT note_no, real_pitch, updated_at FROM notes WHERE note_no = ?",
        (note_no,),
    ).fetchone()


def upsert_note(db: sqlite3.Connection, note_no: int, real_pitch: int) -> bool:
    """录入或修改一个实音。返回 True 表示实际发生了变化。"""
    existing = get_note(db, note_no)
    if existing is None:
        db.execute(
            "INSERT INTO notes(note_no, real_pitch, updated_at) VALUES (?, ?, ?)",
            (note_no, real_pitch, utcnow()),
        )
        db.execute(
            "INSERT INTO score_edits(note_no, old_pitch, new_pitch, created_at)"
            " VALUES (?, NULL, ?, ?)",
            (note_no, real_pitch, utcnow()),
        )
        return True
    if existing["real_pitch"] == real_pitch:
        return False
    now = utcnow()
    db.execute(
        "UPDATE notes SET real_pitch = ?, updated_at = ? WHERE note_no = ?",
        (real_pitch, now, note_no),
    )
    db.execute(
        "INSERT INTO score_edits(note_no, old_pitch, new_pitch, created_at)"
        " VALUES (?, ?, ?, ?)",
        (note_no, existing["real_pitch"], real_pitch, now),
    )
    return True


# ---------------------------------------------------------------- 发谱

def list_issues(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT version, label, shift, issued_at FROM issues ORDER BY version"
    ).fetchall()


def get_issue(db: sqlite3.Connection, version: int) -> sqlite3.Row | None:
    return db.execute(
        "SELECT version, label, shift, issued_at FROM issues WHERE version = ?",
        (version,),
    ).fetchone()


def issue_part(db: sqlite3.Connection, label: str, shift: int) -> int:
    """发一份分谱：取此刻整份总谱快照，记谱音 = 实音 + shift。返回新版号。"""
    row = db.execute("SELECT COALESCE(MAX(version), 0) + 1 AS v FROM issues").fetchone()
    version = row["v"]
    db.execute(
        "INSERT INTO issues(version, label, shift, issued_at) VALUES (?, ?, ?, ?)",
        (version, label, shift, utcnow()),
    )
    db.execute(
        """
        INSERT INTO part_snapshots(version, note_no, notated_pitch, real_pitch)
        SELECT ?, note_no, real_pitch + ?, real_pitch FROM notes
        """,
        (version, shift),
    )
    return version


def get_snapshot(db: sqlite3.Connection, version: int) -> list[sqlite3.Row]:
    return db.execute(
        """
        SELECT s.note_no, s.notated_pitch, s.real_pitch,
               i.shift, i.label, i.issued_at
        FROM part_snapshots s JOIN issues i ON i.version = s.version
        WHERE s.version = ? ORDER BY s.note_no
        """,
        (version,),
    ).fetchall()


# ---------------------------------------------------------------- 勘误

def _touched_between_issue_and_batch(
    db: sqlite3.Connection, note_no: int, version: int, batch_started_at: str
) -> bool:
    """该音在版谱发出之后、本批开始处理之前，是否被总谱动过。"""
    row = db.execute(
        """
        SELECT 1 FROM score_edits e JOIN issues i ON i.version = ?
        WHERE e.note_no = ?
          AND e.created_at > i.issued_at
          AND e.created_at <= ?
        LIMIT 1
        """,
        (version, note_no, batch_started_at),
    ).fetchone()
    return row is not None


def process_errata(
    db: sqlite3.Connection, entries: list[dict[str, int]]
) -> dict[str, Any]:
    """批量处理勘误。

    entries: [{"version": int, "note_no": int, "new_notated_pitch": int}, ...]
    同一事务内完成；BEGIN IMMEDIATE 保证并发批次串行化。
    同一个音的多条勘误折回一致、且发谱后总谱未动过该音，才合并写回一次；
    其余条目记为 conflict 并保留现值，同批其他音不受影响。
    """
    if not entries:
        raise ValidationError("没有可处理的勘误条目")

    db.execute("BEGIN IMMEDIATE")
    try:
        batch_id = uuid.uuid4().hex[:12]
        # 判定“发谱后是否动过该音”的上界：拿到写锁、开始处理的时刻。
        # 此时间点之后其他写入者拿不到锁，保证判定与写回在同一串行视图内。
        batch_started_at = utcnow()
        merged: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []

        # 按音符编号归组（同一音可能在不同调的分谱上各改一次）
        groups: dict[int, list[dict[str, int]]] = defaultdict(list)
        for e in entries:
            groups[e["note_no"]].append(e)

        def record(item: dict, status: str, reason: str | None, folded: int | None):
            db.execute(
                """
                INSERT INTO errata(batch_id, version, note_no, new_notated_pitch,
                                   folded_pitch, status, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (batch_id, item["version"], item["note_no"],
                 item["new_notated_pitch"], folded, status, reason, utcnow()),
            )

        for note_no in sorted(groups):
            items = groups[note_no]

            # 1) 逐条做静态校验并折回；无效条目各自记冲突，同音其余条目继续处理
            folded_items: list[tuple[dict, int]] = []
            for item in items:
                version = item["version"]
                new_notated = item["new_notated_pitch"]
                issue = get_issue(db, version)
                if issue is None:
                    record(item, "conflict", f"版号 {version} 不存在", None)
                    conflicts.append({**item, "reason": f"版号 {version} 不存在"})
                    continue
                snap = db.execute(
                    "SELECT 1 FROM part_snapshots WHERE version=? AND note_no=?",
                    (version, note_no),
                ).fetchone()
                if snap is None:
                    reason = f"版号 {version} 的分谱中没有音符 {note_no}"
                    record(item, "conflict", reason, None)
                    conflicts.append({**item, "reason": reason})
                    continue
                folded = new_notated - issue["shift"]
                if not 0 <= folded <= 127:
                    reason = f"折回实音 {folded} 超出 MIDI 范围 0-127"
                    record(item, "conflict", reason, folded)
                    conflicts.append({**item, "reason": reason})
                    continue
                folded_items.append((item, folded))

            if not folded_items:
                # 该音所有条目都不成立，无法合并（冲突已逐条记录）
                continue

            # 2) 同一音的改法折回后必须一致
            distinct = {folded for _, folded in folded_items}
            if len(distinct) > 1:
                detail = "; ".join(
                    f"版号 {it['version']} 记谱 {it['new_notated_pitch']} → 实音 {f}"
                    for it, f in folded_items
                )
                reason = f"同一音符折回结果不一致：{detail}"
                for item, folded in folded_items:
                    record(item, "conflict", reason, folded)
                    conflicts.append({**item, "folded_pitch": folded, "reason": reason})
                continue

            target = folded_items[0][1]
            current = get_note(db, note_no)
            current_pitch = current["real_pitch"] if current else None

            # 3) 这些分谱发出后、本批开始前，总谱动过该音吗？
            touched_versions = sorted({
                it["version"] for it, _ in folded_items
                if _touched_between_issue_and_batch(
                    db, note_no, it["version"], batch_started_at
                )
            })
            if touched_versions:
                reason = (
                    f"总谱在版号 {','.join(map(str, touched_versions))} "
                    f"发谱后已改动该音（现值 {current_pitch}），保留现值"
                )
                for item, folded in folded_items:
                    record(item, "conflict", reason, folded)
                    conflicts.append({**item, "folded_pitch": folded, "reason": reason})
                continue

            # 4) 一致且未被动过 → 整组合并写回一次
            if current_pitch == target:
                reason = f"折回后与现值 {current_pitch} 一致，无需改写"
                for item, folded in folded_items:
                    record(item, "merged", reason, folded)
                    merged.append({**item, "folded_pitch": folded, "reason": reason})
                continue

            upsert_note(db, note_no, target)
            reason = (
                f"合并 {len(folded_items)} 条勘误，实音 {current_pitch} → {target}"
            )
            for item, folded in folded_items:
                record(item, "merged", reason, folded)
                merged.append({**item, "folded_pitch": folded, "reason": reason})

        db.commit()
        return {
            "batch_id": batch_id,
            "total": len(entries),
            "merged_count": len(merged),
            "conflict_count": len(conflicts),
            "merged": merged,
            "conflicts": conflicts,
        }
    except Exception:
        db.rollback()
        raise


def list_errata_batches(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute(
        """
        SELECT batch_id,
               MIN(created_at) AS created_at,
               COUNT(*) AS item_count,
               SUM(status='merged') AS merged_count,
               SUM(status='conflict') AS conflict_count
        FROM errata GROUP BY batch_id ORDER BY MIN(id) DESC
        """
    ).fetchall()


def get_batch(db: sqlite3.Connection, batch_id: str) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT * FROM errata WHERE batch_id=? ORDER BY id", (batch_id,)
    ).fetchall()
