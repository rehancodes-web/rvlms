import sqlite3
import threading
import time
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    roll_no      TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    program      TEXT NOT NULL DEFAULT '',
    semester     TEXT NOT NULL DEFAULT '',
    parent_phone TEXT NOT NULL            -- normalized, e.g. 919876543210
);

-- Which WhatsApp number may see which student (siblings = several rows)
CREATE TABLE IF NOT EXISTS parent_links (
    wa_phone  TEXT NOT NULL,
    roll_no   TEXT NOT NULL REFERENCES students(roll_no) ON DELETE CASCADE,
    consent   INTEGER NOT NULL DEFAULT 0,
    linked_at INTEGER NOT NULL,
    PRIMARY KEY (wa_phone, roll_no)
);

-- Conversation state per WhatsApp number
CREATE TABLE IF NOT EXISTS sessions (
    wa_phone        TEXT PRIMARY KEY,
    state           TEXT NOT NULL DEFAULT 'new',  -- new | awaiting_roll | awaiting_consent | ready
    pending_roll    TEXT,
    active_roll     TEXT,
    last_inbound_at INTEGER,
    opted_out       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS marks (
    roll_no      TEXT NOT NULL,
    exam_name    TEXT NOT NULL,
    subject      TEXT NOT NULL,
    marks        REAL NOT NULL,
    max_marks    REAL NOT NULL,
    published_at INTEGER NOT NULL,
    PRIMARY KEY (roll_no, exam_name, subject)
);

CREATE TABLE IF NOT EXISTS attendance (
    roll_no    TEXT NOT NULL,
    subject    TEXT NOT NULL,
    attended   INTEGER NOT NULL,
    total      INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (roll_no, subject)
);

-- One row per missed class
CREATE TABLE IF NOT EXISTS absences (
    roll_no TEXT NOT NULL,
    date    TEXT NOT NULL,                 -- YYYY-MM-DD
    subject TEXT NOT NULL,
    period  TEXT NOT NULL DEFAULT '',      -- optional, e.g. "P3" or "10:00"
    PRIMARY KEY (roll_no, date, subject, period)
);

-- Meta retries webhooks; this stops the same message being handled twice
CREATE TABLE IF NOT EXISTS processed_messages (
    msg_id      TEXT PRIMARY KEY,
    received_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS message_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    wa_phone   TEXT NOT NULL,
    direction  TEXT NOT NULL,             -- in | out
    body       TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""


def now() -> int:
    return int(time.time())


@dataclass
class Session:
    wa_phone: str
    state: str
    pending_roll: str | None
    active_roll: str | None
    last_inbound_at: int | None
    opted_out: bool


@dataclass
class Student:
    roll_no: str
    name: str
    program: str
    semester: str
    parent_phone: str


class Database:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self.lock = threading.RLock()

    def _q(self, sql, params=()):
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def _w(self, sql, params=()):
        with self.lock, self.conn:
            return self.conn.execute(sql, params)

    def _wmany(self, sql, rows):
        with self.lock, self.conn:
            self.conn.executemany(sql, rows)

    # ---- sessions ----
    def get_session(self, phone: str) -> Session:
        self._w("INSERT OR IGNORE INTO sessions (wa_phone) VALUES (?)", (phone,))
        r = self._q("SELECT * FROM sessions WHERE wa_phone = ?", (phone,))[0]
        return Session(r["wa_phone"], r["state"], r["pending_roll"], r["active_roll"],
                       r["last_inbound_at"], bool(r["opted_out"]))

    def update_session(self, phone: str, **fields):
        allowed = {"state", "pending_roll", "active_roll", "last_inbound_at", "opted_out"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"Unknown session fields: {bad}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        self._w(f"UPDATE sessions SET {cols} WHERE wa_phone = ?", (*fields.values(), phone))

    def mark_processed(self, msg_id: str) -> bool:
        """True if this message id is new, False if already handled."""
        cur = self._w("INSERT OR IGNORE INTO processed_messages VALUES (?, ?)", (msg_id, now()))
        return cur.rowcount == 1

    def log(self, phone: str, direction: str, body: str):
        self._w("INSERT INTO message_log (wa_phone, direction, body, created_at) VALUES (?, ?, ?, ?)",
                (phone, direction, body, now()))

    # ---- students and links ----
    def get_student(self, roll: str) -> Student | None:
        rows = self._q("SELECT * FROM students WHERE roll_no = ?", (roll,))
        return Student(**dict(rows[0])) if rows else None

    def upsert_link(self, phone: str, roll: str, consent: bool):
        self._w("""INSERT INTO parent_links (wa_phone, roll_no, consent, linked_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT (wa_phone, roll_no) DO UPDATE SET consent = excluded.consent""",
                (phone, roll, int(consent), now()))

    def delete_link(self, phone: str, roll: str):
        self._w("DELETE FROM parent_links WHERE wa_phone = ? AND roll_no = ?", (phone, roll))

    def is_linked(self, phone: str, roll: str) -> bool:
        return bool(self._q("SELECT 1 FROM parent_links WHERE wa_phone = ? AND roll_no = ? AND consent = 1",
                            (phone, roll)))

    def linked_students(self, phone: str) -> list[Student]:
        rows = self._q("""SELECT s.* FROM parent_links l JOIN students s USING (roll_no)
                          WHERE l.wa_phone = ? AND l.consent = 1
                            AND s.parent_phone = l.wa_phone   -- drops links if records change
                          ORDER BY l.linked_at, s.roll_no""", (phone,))
        return [Student(**dict(r)) for r in rows]

    # ---- academic data ----
    def latest_exam(self, roll: str):
        top = self._q("""SELECT exam_name FROM marks WHERE roll_no = ?
                         GROUP BY exam_name ORDER BY MAX(published_at) DESC, exam_name DESC LIMIT 1""", (roll,))
        if not top:
            return None, []
        exam = top[0]["exam_name"]
        rows = self._q("SELECT subject, marks, max_marks FROM marks WHERE roll_no = ? AND exam_name = ? ORDER BY subject",
                       (roll, exam))
        return exam, rows

    def mark_subjects(self, roll: str) -> list[str]:
        return [r["subject"] for r in self._q("SELECT DISTINCT subject FROM marks WHERE roll_no = ? ORDER BY subject",
                                              (roll,))]

    def subject_history(self, roll: str, subject: str):
        """All exams for one subject, newest first (subject matched case-insensitively)."""
        return self._q("""SELECT exam_name, subject, marks, max_marks, published_at FROM marks
                          WHERE roll_no = ? AND subject = ? COLLATE NOCASE
                          ORDER BY published_at DESC, exam_name DESC""", (roll, subject))

    def absences(self, roll: str, subject: str | None = None):
        """Missed classes, newest first; optionally for one subject."""
        if subject:
            return self._q("""SELECT date, subject, period FROM absences
                              WHERE roll_no = ? AND subject = ? COLLATE NOCASE
                              ORDER BY date DESC, period""", (roll, subject))
        return self._q("SELECT date, subject, period FROM absences WHERE roll_no = ? ORDER BY date DESC, subject, period",
                       (roll,))

    def absence_subjects(self, roll: str) -> list[str]:
        return [r["subject"] for r in self._q("SELECT DISTINCT subject FROM absences WHERE roll_no = ?", (roll,))]

    def upsert_absences(self, rows):
        self._wmany("INSERT OR IGNORE INTO absences (roll_no, date, subject, period) VALUES (?, ?, ?, ?)", rows)

    def attendance(self, roll: str):
        return self._q("SELECT subject, attended, total, updated_at FROM attendance WHERE roll_no = ? ORDER BY subject",
                       (roll,))

    def upsert_students(self, rows):
        self._wmany("""INSERT INTO students (roll_no, name, program, semester, parent_phone) VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT (roll_no) DO UPDATE SET name = excluded.name, program = excluded.program,
                         semester = excluded.semester, parent_phone = excluded.parent_phone""", rows)

    def upsert_marks(self, rows):
        self._wmany("""INSERT INTO marks (roll_no, exam_name, subject, marks, max_marks, published_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT (roll_no, exam_name, subject) DO UPDATE SET marks = excluded.marks,
                         max_marks = excluded.max_marks, published_at = excluded.published_at""", rows)

    def upsert_attendance(self, rows):
        self._wmany("""INSERT INTO attendance (roll_no, subject, attended, total, updated_at) VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT (roll_no, subject) DO UPDATE SET attended = excluded.attended,
                         total = excluded.total, updated_at = excluded.updated_at""", rows)

    def recipients_for_exam(self, exam: str):
        """Consented, not opted-out parents whose student has marks for this exam."""
        return self._q("""SELECT DISTINCT l.wa_phone, s.roll_no, s.name FROM parent_links l
                          JOIN students s ON s.roll_no = l.roll_no AND s.parent_phone = l.wa_phone
                          JOIN sessions ss ON ss.wa_phone = l.wa_phone
                          WHERE l.consent = 1 AND ss.opted_out = 0
                            AND EXISTS (SELECT 1 FROM marks m WHERE m.roll_no = s.roll_no AND m.exam_name = ?)
                          ORDER BY l.wa_phone, s.roll_no""", (exam,))
