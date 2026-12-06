-- 谱务勘误系统数据库结构
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- 一个声部的总谱：按固定音符编号保存实音（MIDI 半音数，60 = C4）
CREATE TABLE IF NOT EXISTS notes (
    note_no     INTEGER PRIMARY KEY,
    real_pitch  INTEGER NOT NULL CHECK (real_pitch BETWEEN 0 AND 127),
    updated_at  TEXT NOT NULL
);

-- 每次发分谱生成一个版号；shift = 记谱音 - 实音 的半音差（可正可负）
CREATE TABLE IF NOT EXISTS issues (
    version     INTEGER PRIMARY KEY,
    label       TEXT NOT NULL,
    shift       INTEGER NOT NULL,
    issued_at   TEXT NOT NULL
);

-- 发谱时刻的整份快照：旧版按号查看原样，不随后续改音变化
CREATE TABLE IF NOT EXISTS part_snapshots (
    version         INTEGER NOT NULL,
    note_no         INTEGER NOT NULL,
    notated_pitch   INTEGER NOT NULL,
    real_pitch      INTEGER NOT NULL,
    PRIMARY KEY (version, note_no),
    FOREIGN KEY (version) REFERENCES issues(version)
);

-- 勘误批次摘要：一批一行，总条数/合并数/冲突数在提交时直接落表，
-- 列表与分页只读这张小表，无需扫描 errata 明细。
-- seq 为自增入库序号，既是稳定的分页游标，也定义“从新到旧”的顺序。
-- 旧库迁移来的批次计数字段先为 NULL，首次在列表中出现时只按本页批次回填。
CREATE TABLE IF NOT EXISTS errata_batches (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id        TEXT NOT NULL UNIQUE,
    created_at      TEXT NOT NULL,
    item_count      INTEGER,
    merged_count    INTEGER,
    conflict_count  INTEGER
);

-- 勘误批次处理结果（含被驳回的冲突条目，全程留痕）
CREATE TABLE IF NOT EXISTS errata (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id          TEXT NOT NULL,
    version           INTEGER NOT NULL,
    note_no           INTEGER NOT NULL,
    new_notated_pitch INTEGER NOT NULL,
    folded_pitch      INTEGER,
    status            TEXT NOT NULL CHECK (status IN ('merged', 'conflict')),
    reason            TEXT,
    created_at        TEXT NOT NULL
);

-- 总谱实音修改审计：用于判断“发谱后该音有没有被动过”
CREATE TABLE IF NOT EXISTS score_edits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    note_no     INTEGER NOT NULL,
    old_pitch   INTEGER,
    new_pitch   INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_errata_batch ON errata(batch_id);
CREATE INDEX IF NOT EXISTS idx_snap_version ON part_snapshots(version);
