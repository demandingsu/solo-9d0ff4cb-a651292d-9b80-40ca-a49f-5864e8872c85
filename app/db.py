"""SQLite 连接与表结构。

设计口径：
- 必修课程存「必修学时」required_hours；
- 每门必修可挂多个「认可组合」combos，每个组合由若干外校课程构件组成；
- 学生已修外校记录 student_records 最多 16 条（应用层强制）；
- 确认抵认 recognitions + recognition_records 固化「每门必修只认一个组合、
  每条外校记录只用一次」，数据库唯一约束兜底；
- 试算 trials 只保存请求与结果快照，绝不写入 recognition_records，即「试算不占记录」。
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def db_path() -> Path:
    """数据库文件路径：环境变量 DB_PATH 优先（容器内指向 /data/credit.db）。"""
    raw = os.environ.get("DB_PATH")
    return Path(raw) if raw else PROJECT_ROOT / "data" / "credit.db"


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path) if path else db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def get_conn():
    """FastAPI 依赖：每请求一个连接，结束即关闭（写事务由 service 层提交）。"""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def immediate_tx(conn: sqlite3.Connection):
    """显式 ``BEGIN IMMEDIATE`` 写事务：开局即取 RESERVED 写锁。

    用于「先检查状态、再写入」的关键路径（确认批次 / 组合撤回）：
    两个写事务在 BEGIN IMMEDIATE 处串行，后到者在 busy_timeout 内等锁，
    拿到锁后看到的一定是已提交的最新状态，从而堵住「校验通过后、写入前
    组合被撤回」这类交错窗口。块内异常 → rollback 并原样抛出；正常结束 → commit。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    id         TEXT PRIMARY KEY,          -- 学号
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 外校课程目录：认可组合的构件来源
CREATE TABLE IF NOT EXISTS ext_courses (
    code  TEXT PRIMARY KEY,               -- 外校课程代码
    name  TEXT NOT NULL,
    hours INTEGER NOT NULL CHECK (hours > 0)  -- 外校课标准学时
);

-- 校内必修课程（含必修学时）
CREATE TABLE IF NOT EXISTS required_courses (
    id             TEXT PRIMARY KEY,     -- R1 ...
    code           TEXT NOT NULL UNIQUE,  -- 校内课程代码
    name           TEXT NOT NULL,
    required_hours INTEGER NOT NULL CHECK (required_hours > 0)
);

-- 认可的外校课组合：每门必修可有多个候选组合
CREATE TABLE IF NOT EXISTS combos (
    id                  TEXT PRIMARY KEY, -- C11 ...
    required_course_id  TEXT NOT NULL REFERENCES required_courses(id),
    name                TEXT NOT NULL,
    note                TEXT
);
CREATE INDEX IF NOT EXISTS idx_combos_req ON combos(required_course_id);

-- 组合明细：一个组合 = 若干外校课程构件
CREATE TABLE IF NOT EXISTS combo_items (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    combo_id TEXT NOT NULL REFERENCES combos(id) ON DELETE CASCADE,
    ext_code TEXT NOT NULL REFERENCES ext_courses(code),
    UNIQUE(combo_id, ext_code)
);
CREATE INDEX IF NOT EXISTS idx_combo_items_combo ON combo_items(combo_id);

-- 该生已修的外校记录（最多 16 条，应用层强制；同一学生同一外校代码仅一条）
CREATE TABLE IF NOT EXISTS student_records (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id TEXT NOT NULL REFERENCES students(id),
    ext_code   TEXT NOT NULL REFERENCES ext_courses(code),
    hours      INTEGER NOT NULL CHECK (hours > 0),  -- 成绩单记载学时
    term       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(student_id, ext_code)
);
CREATE INDEX IF NOT EXISTS idx_records_student ON student_records(student_id);

-- 已确认抵认：每生每门必修至多一条
CREATE TABLE IF NOT EXISTS recognitions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id         TEXT NOT NULL REFERENCES students(id),
    required_course_id TEXT NOT NULL REFERENCES required_courses(id),
    combo_id           TEXT NOT NULL REFERENCES combos(id),
    batch_id           TEXT NOT NULL,               -- 一次整批确认的批次号
    confirmed_at       TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(student_id, required_course_id)
);
CREATE INDEX IF NOT EXISTS idx_recognitions_student ON recognitions(student_id);

-- 确认实际占用的外校记录：一条记录全局只能被一条确认引用
CREATE TABLE IF NOT EXISTS recognition_records (
    recognition_id INTEGER NOT NULL REFERENCES recognitions(id) ON DELETE CASCADE,
    record_id      INTEGER NOT NULL REFERENCES student_records(id),
    PRIMARY KEY (recognition_id, record_id),
    UNIQUE(record_id)
);

-- 试算单：持久化请求与结果快照，支持「旧试算」事后确认与冲突演示
CREATE TABLE IF NOT EXISTS trials (
    id               TEXT PRIMARY KEY,   -- T-XXXXXXXXXXXX
    student_id       TEXT NOT NULL REFERENCES students(id),
    status           TEXT NOT NULL,      -- draft / confirmed / conflict
    tentative_json   TEXT NOT NULL,      -- 老师暂选 [{required_course_id, combo_id}]
    result_json      TEXT NOT NULL,      -- 试算对比结果快照
    base_state_json  TEXT NOT NULL,      -- 试算时记录/确认态指纹
    created_at       TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    confirmed_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_trials_student ON trials(student_id);

-- 组合撤回单：教务按组合编号撤回批错组合。
-- 一个组合至多一条撤回单（UNIQUE(combo_id)）：重复撤回幂等返回同一条单与同一份名单。
-- 注意：combos 行本身保留（撤回标记以本表存在为准），目录/试算/确认据此排除。
CREATE TABLE IF NOT EXISTS combo_revocations (
    id                     TEXT PRIMARY KEY,      -- RV-XXXXXXXXXXXX
    combo_id               TEXT NOT NULL UNIQUE REFERENCES combos(id),
    reason                 TEXT,                  -- 撤回原因（教务填写）
    operator               TEXT,                   -- 操作人
    revoked_at             TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    affected_count         INTEGER NOT NULL DEFAULT 0,  -- 撤回瞬间已落账并被作废的抵认条数
    student_count          INTEGER NOT NULL DEFAULT 0,  -- 涉及学号数
    released_record_count  INTEGER NOT NULL DEFAULT 0   -- 释放的外校修课记录条数
);

-- 撤回名单快照：撤回生效那一刻「已经落账且使用该组合」的抵认，
-- 冻结学号 / 必修课 / 原确认批次等关键信息；随后 recognitions 行被删除，
-- 重复撤回或事后查询仍得到这同一份名单。
CREATE TABLE IF NOT EXISTS revocation_affected (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    revocation_id      TEXT NOT NULL REFERENCES combo_revocations(id) ON DELETE CASCADE,
    recognition_id     INTEGER,                    -- 原 recognitions.id（作废删除后仅作溯源）
    student_id         TEXT NOT NULL,              -- 受影响学号
    student_name       TEXT,
    required_course_id TEXT NOT NULL,              -- 受影响必修课
    required_code      TEXT,
    required_name      TEXT,
    combo_id           TEXT NOT NULL,
    combo_name         TEXT,
    batch_id           TEXT NOT NULL,              -- 原确认批次号
    confirmed_at       TEXT,
    seq                INTEGER NOT NULL            -- 名单内顺序
);
CREATE INDEX IF NOT EXISTS idx_rev_affected_rev ON revocation_affected(revocation_id);
CREATE INDEX IF NOT EXISTS idx_rev_affected_student ON revocation_affected(student_id);

-- 每条被作废抵认当时占用、撤回后释放的外校修课记录（名单内的占用明细快照）
CREATE TABLE IF NOT EXISTS revocation_affected_records (
    affected_id INTEGER NOT NULL REFERENCES revocation_affected(id) ON DELETE CASCADE,
    record_id   INTEGER,
    ext_code    TEXT NOT NULL,
    ext_name    TEXT,
    hours       INTEGER,
    term        TEXT,
    PRIMARY KEY (affected_id, ext_code)
);
"""


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
