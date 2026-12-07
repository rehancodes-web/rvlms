"""Admin commands for college staff.

  py -m app.cli import-students students.csv     roll_no,name,program,semester,parent_phone
  py -m app.cli import-marks marks.csv           roll_no,exam_name,subject,marks,max_marks
  py -m app.cli import-attendance attendance.csv roll_no,subject,attended,total
  py -m app.cli import-absences absences.csv     roll_no,date,subject[,period]  (one row per missed class)
  py -m app.cli notify "Sem 5 Internal 2"        send the results template to linked parents
  py -m app.cli seed-demo                        load sample data for testing
"""
import argparse
import csv
import sys
import time

from .config import Settings
from .db import Database, now
from .util import normalize_phone, normalize_roll, parse_date
from .whatsapp import make_sender

COLUMNS = {
    "students": ["roll_no", "name", "program", "semester", "parent_phone"],
    "marks": ["roll_no", "exam_name", "subject", "marks", "max_marks"],
    "attendance": ["roll_no", "subject", "attended", "total"],
    "absences": ["roll_no", "date", "subject"],  # optional 4th column: period
}


def read_csv(path: str, kind: str) -> list[dict]:
    # utf-8-sig handles CSVs saved from Excel
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = [h.strip().lower() for h in (reader.fieldnames or [])]
        missing = [c for c in COLUMNS[kind] if c not in headers]
        if missing:
            sys.exit(f"{path}: missing columns {missing}. Expected: {','.join(COLUMNS[kind])}")
        rows = []
        for line_no, row in enumerate(reader, start=2):
            row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            if not any(row.values()):
                continue
            empty = [c for c in COLUMNS[kind] if not row.get(c) and c not in ("program", "semester")]
            if empty:
                sys.exit(f"{path} line {line_no}: empty {empty}")
            row["_line"] = line_no
            rows.append(row)
        return rows


def _number(value: str, path: str, line: int, col: str) -> float:
    try:
        return float(value)
    except ValueError:
        sys.exit(f"{path} line {line}: {col} must be a number, got {value!r}")


def import_students(db: Database, settings: Settings, path: str) -> int:
    rows = []
    for r in read_csv(path, "students"):
        phone = normalize_phone(r["parent_phone"], settings.country_code)
        if len(phone) < 11:
            sys.exit(f"{path} line {r['_line']}: parent_phone {r['parent_phone']!r} doesn't look like a mobile number")
        rows.append((normalize_roll(r["roll_no"]), r["name"], r.get("program", ""), r.get("semester", ""), phone))
    db.upsert_students(rows)
    return len(rows)


def import_marks(db: Database, path: str) -> int:
    ts = now()
    rows = []
    for r in read_csv(path, "marks"):
        m = _number(r["marks"], path, r["_line"], "marks")
        mx = _number(r["max_marks"], path, r["_line"], "max_marks")
        if mx <= 0 or m < 0 or m > mx:
            sys.exit(f"{path} line {r['_line']}: marks {m} out of {mx} is not valid")
        rows.append((normalize_roll(r["roll_no"]), r["exam_name"], r["subject"], m, mx, ts))
    db.upsert_marks(rows)
    return len(rows)


def import_attendance(db: Database, path: str) -> int:
    ts = now()
    rows = []
    for r in read_csv(path, "attendance"):
        a = int(_number(r["attended"], path, r["_line"], "attended"))
        t = int(_number(r["total"], path, r["_line"], "total"))
        if t <= 0 or a < 0 or a > t:
            sys.exit(f"{path} line {r['_line']}: attended {a} of {t} is not valid")
        rows.append((normalize_roll(r["roll_no"]), r["subject"], a, t, ts))
    db.upsert_attendance(rows)
    return len(rows)


def import_absences(db: Database, path: str) -> int:
    rows = []
    for r in read_csv(path, "absences"):
        day = parse_date(r["date"])
        if not day:
            sys.exit(f"{path} line {r['_line']}: can't read date {r['date']!r} (use 2026-12-04 or 04-12-2026)")
        rows.append((normalize_roll(r["roll_no"]), day, r["subject"], r.get("period", "")))
    db.upsert_absences(rows)
    return len(rows)


def notify(db: Database, settings: Settings, sender, exam: str) -> tuple[int, int]:
    """Send the approved results template. Parents reply MARKS (or tap the button) to see marks."""
    sent = failed = 0
    for r in db.recipients_for_exam(exam):
        try:
            sender.send_template(r["wa_phone"], settings.results_template, settings.template_lang,
                                 [r["name"], exam])
            # Point the parent at this student so "MARKS" shows the right one
            db.update_session(r["wa_phone"], active_roll=r["roll_no"])
            db.log(r["wa_phone"], "out", f"[template {settings.results_template}: {r['name']} / {exam}]")
            sent += 1
        except Exception as e:  # keep going for everyone else
            print(f"  failed for {r['wa_phone']}: {e}")
            failed += 1
        time.sleep(0.05)  # stay well under Meta's per-second limit
    return sent, failed


def seed_demo(db: Database, settings: Settings):
    cc = settings.country_code
    db.upsert_students([
        ("21CS045", "Rahul Sharma", "B.Tech CSE", "5", normalize_phone("9876543210", cc)),
        ("23CS112", "Ananya Sharma", "B.Tech CSE", "1", normalize_phone("9876543210", cc)),
        ("21ME012", "Arjun Verma", "B.Tech ME", "5", normalize_phone("9123456780", cc)),
    ])
    t = now()
    db.upsert_marks([
        ("21CS045", "Sem 5 Internal 1", "Maths", 30, 50, t - 86400 * 40),
        ("21CS045", "Sem 5 Internal 1", "DSA", 35, 50, t - 86400 * 40),
        ("21CS045", "Sem 5 Internal 2", "Maths", 38, 50, t),
        ("21CS045", "Sem 5 Internal 2", "DSA", 42, 50, t),
        ("21CS045", "Sem 5 Internal 2", "DBMS", 35, 50, t),
        ("23CS112", "Sem 1 Internal 1", "Physics", 44, 50, t),
        ("23CS112", "Sem 1 Internal 1", "Programming", 47, 50, t),
        ("21ME012", "Sem 5 Internal 2", "Thermodynamics", 29, 50, t),
    ])
    db.upsert_attendance([
        ("21CS045", "Maths", 28, 32, t),
        ("21CS045", "DSA", 30, 32, t),
        ("21CS045", "DBMS", 20, 30, t),
    ])
    # Matches the totals above: DBMS 10 missed, Maths 4, DSA 2
    missed = {
        "2026-12-04": ["DBMS", "Maths"], "2026-12-02": ["DBMS"], "2026-11-28": ["DBMS", "DSA"],
        "2026-11-25": ["DBMS"], "2026-11-21": ["DBMS", "Maths"], "2026-11-18": ["DBMS"],
        "2026-11-14": ["DBMS", "Maths", "DSA"], "2026-11-11": ["DBMS"], "2026-11-07": ["DBMS"],
        "2026-11-04": ["DBMS", "Maths"],
    }
    db.upsert_absences([("21CS045", day, subj, "") for day, subjects in missed.items() for subj in subjects])


def main(argv=None):
    p = argparse.ArgumentParser(prog="py -m app.cli", description="Parent Connect admin")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("import-students", "import-marks", "import-attendance", "import-absences"):
        sub.add_parser(name).add_argument("csv_file")
    n = sub.add_parser("notify")
    n.add_argument("exam_name")
    n.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    sub.add_parser("seed-demo")
    args = p.parse_args(argv)

    settings = Settings()
    db = Database(settings.db_path)

    if args.cmd == "import-students":
        print(f"Imported {import_students(db, settings, args.csv_file)} students")
    elif args.cmd == "import-marks":
        print(f"Imported {import_marks(db, args.csv_file)} mark rows")
    elif args.cmd == "import-attendance":
        print(f"Imported {import_attendance(db, args.csv_file)} attendance rows")
    elif args.cmd == "import-absences":
        print(f"Imported {import_absences(db, args.csv_file)} absences")
    elif args.cmd == "seed-demo":
        seed_demo(db, settings)
        print(f"Demo data loaded into {settings.db_path}")
    elif args.cmd == "notify":
        count = len(db.recipients_for_exam(args.exam_name))
        if count == 0:
            sys.exit(f"Nobody to notify for {args.exam_name!r} (check the exam name and that parents are linked).")
        mode = "PRINT ONLY (DRY_RUN=1)" if settings.dry_run else "SEND ON WHATSAPP"
        if not args.yes and input(f"{mode}: notify {count} parent(s) about {args.exam_name!r}? [y/N] ").lower() != "y":
            sys.exit("Cancelled.")
        sent, failed = notify(db, settings, make_sender(settings), args.exam_name)
        print(f"Sent {sent}, failed {failed}")


if __name__ == "__main__":
    main()
