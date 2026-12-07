"""The parent conversation. Parents always message first; the bot only replies.

States per WhatsApp number:
  new              -> nothing linked yet
  awaiting_roll    -> we asked for a roll number
  awaiting_consent -> roll matched this number, waiting for YES
  ready            -> at least one student linked, menu mode
"""
import logging
import math
import re

from .db import Database, Student, now
from .util import fmt_day, fmt_num, normalize_phone, normalize_roll, pct

log = logging.getLogger("parent_connect.bot")

STOP_WORDS = {"stop", "unsubscribe"}
START_WORDS = {"start", "subscribe"}
CANCEL_WORDS = {"cancel", "menu", "back"}
GREETINGS = {"hi", "hii", "hello", "hey", "help", "namaste"}
YES_WORDS = {"yes", "y", "consent_yes", "haan", "ha"}
NO_WORDS = {"no", "n", "consent_no", "nahi"}

ALIASES = {
    "1": "marks", "2": "attendance", "3": "more",
    "more": "more", "more options": "more", "other": "more", "options": "more",
    "add": "add", "add student": "add",
    "attendance_subjects": "attendance_subjects", "other subject": "attendance_subjects",
    "attendance_all": "attendance_all", "all subjects": "attendance_all",
    "marks_subjects": "marks_subjects", "marks_all": "marks_all",
    "absences": "absences", "absent history": "absences",
}

# Typed requests: first keyword found wins, e.g. "can i see attendance pls" -> attendance
KEYWORDS = [
    ("add", ("add student", "add my", "add child", "link another", "another child")),
    ("absences", ("absent", "absence", "missed", "leave", "bunk")),
    ("attendance", ("attend", "present", "hajri")),
    ("marks", ("mark", "result", "score", "grade", "exam")),
    ("switch", ("switch", "sibling", "brother", "sister", "other child", "change student")),
]

MAIN_BUTTONS = [("marks", "📊 Marks"), ("attendance", "📅 Attendance"), ("more", "☰ More options")]
SUBJECT_BUTTONS = [("attendance_subjects", "📚 Other subject"), ("marks", "📊 Marks"), ("menu", "🏠 Main menu")]
ABSENCE_BUTTONS = [("attendance", "📅 Attendance"), ("marks", "📊 Marks"), ("menu", "🏠 Main menu")]
MARK_SUBJECT_BUTTONS = [("marks_subjects", "📚 Other subject"), ("attendance", "📅 Attendance"), ("menu", "🏠 Main menu")]


def find_name(names: list[str], key: str) -> str | None:
    """Find a subject name typed inside the message, e.g. 'dbms marks pls' -> 'DBMS' (longest name wins)."""
    for name in sorted(names, key=len, reverse=True):
        if re.search(rf"(?<!\w){re.escape(name.lower())}(?!\w)", key):
            return name
    return None


def intent(key: str) -> str | None:
    if key in ALIASES:
        return ALIASES[key]
    for action, words in KEYWORDS:
        if any(w in key for w in words):
            return action
    return None


class Bot:
    def __init__(self, db: Database, sender, settings):
        self.db = db
        self.sender = sender
        self.s = settings

    # ---------- entry point ----------
    def handle(self, wa_phone: str, text: str | None = None, choice: str | None = None):
        phone = normalize_phone(wa_phone, self.s.country_code)
        raw = (text or "").strip()
        key = (choice or raw).strip().lower()
        self.db.log(phone, "in", choice or raw)

        session = self.db.get_session(phone)
        self.db.update_session(phone, last_inbound_at=now())  # opens Meta's 24h reply window

        if key in STOP_WORDS:
            return self._opt_out(phone)
        if session.opted_out:
            if key in START_WORDS:
                return self._opt_in(phone)
            return self._text(phone, "You've unsubscribed from updates. Send *START* to turn them back on.")

        if session.state == "awaiting_roll":
            return self._receive_roll(phone, raw, key)
        if session.state == "awaiting_consent":
            return self._receive_consent(phone, session.pending_roll, key)

        students = self.db.linked_students(phone)
        if not students:
            return self._ask_roll(phone, first_time=True)

        active = self._active(phone, session.active_roll, students)

        if key.startswith("student:"):
            return self._switch_to(phone, key.split(":", 1)[1].upper(), students)

        if key.startswith("subj:"):
            return self._subject(phone, active, (choice or raw).split(":", 1)[1])
        if key.startswith("msubj:"):
            return self._mark_subject(phone, active, (choice or raw).split(":", 1)[1])

        action = intent(key)
        if action == "marks":
            # "dbms marks" goes straight to that subject, plain "marks" shows the total first
            subject = find_name(self._mark_subject_names(active), key)
            return self._mark_subject(phone, active, subject) if subject else self._marks(phone, active)
        if action == "marks_subjects":
            return self._mark_subject_list(phone, active, "Which subject would you like to check?")
        if action == "marks_all":
            return self._marks_all(phone, active)
        if action == "attendance":
            # "dbms attendance" goes straight to that subject, plain "attendance" shows overall first
            subject = find_name(self._attendance_subject_names(active), key)
            return self._subject(phone, active, subject) if subject else self._attendance(phone, active)
        if action == "absences":
            # "dbms absent" shows only that subject's missed dates
            subject = find_name(self._attendance_subject_names(active) + self.db.absence_subjects(active.roll_no), key)
            return self._absences(phone, active, subject)
        if action == "attendance_subjects":
            return self._subject_list(phone, active, "Which subject would you like to check?")
        if action == "attendance_all":
            return self._attendance_all(phone, active)
        if action == "more":
            return self._more_menu(phone, students)
        if action == "switch":
            return self._switch_menu(phone, active, students)
        if action == "add":
            self.db.update_session(phone, state="awaiting_roll")
            return self._text(phone, "Send the *roll number* of the student you want to add.\n\nSend *CANCEL* to go back.")
        if action is None:  # parent just typed a subject name, e.g. "maths"
            att = find_name(self._attendance_subject_names(active), key)
            mk = find_name(self._mark_subject_names(active), key)
            if att and mk:  # ask which one they meant
                self.sender.send_buttons(phone, f"What would you like to see for *{mk}*?",
                                         [(f"msubj:{mk}", "📊 Marks"), (f"subj:{att}", "📅 Attendance")])
                return self.db.log(phone, "out", f"[marks or attendance for {mk}]")
            if att:
                return self._subject(phone, active, att)
            if mk:
                return self._mark_subject(phone, active, mk)
        return self._menu(phone, active, students)

    # ---------- linking ----------
    def _ask_roll(self, phone: str, first_time: bool):
        self.db.update_session(phone, state="awaiting_roll")
        intro = f"👋 Welcome to *{self.s.university_name} Parent Connect*.\n\n" if first_time else ""
        return self._text(phone, intro +
                          "Please send your ward's *roll number* (for example 21CS045).\n\n"
                          "We'll only link it if this WhatsApp number matches the parent mobile number "
                          "in college records.")

    def _receive_roll(self, phone: str, raw: str, key: str):
        students = self.db.linked_students(phone)
        if key in CANCEL_WORDS | GREETINGS:
            if students:
                self.db.update_session(phone, state="ready")
                return self._menu(phone, self._active(phone, None, students), students)
            return self._ask_roll(phone, first_time=False)

        roll = normalize_roll(raw)
        student = self.db.get_student(roll) if roll else None

        # Same reply for "unknown roll" and "wrong phone", so nobody can probe which roll numbers exist.
        if not student or student.parent_phone != phone:
            log.info("Link refused for %s (roll %r)", phone, roll)
            extra = "\nSend *CANCEL* to go back." if students else ""
            return self._text(phone,
                              "❌ We couldn't link this number to that roll number.\n\n"
                              "Please check the roll number and try again. If it's correct, ask the college "
                              "office to update the parent mobile number on record." + extra)

        if self.db.is_linked(phone, roll):
            self.db.update_session(phone, state="ready", active_roll=roll, pending_roll=None)
            self._text(phone, f"{student.name} is already linked to this number.")
            return self._menu(phone, student, self.db.linked_students(phone))

        self.db.upsert_link(phone, roll, consent=False)
        self.db.update_session(phone, state="awaiting_consent", pending_roll=roll)
        return self._ask_consent(phone, student)

    def _ask_consent(self, phone: str, student: Student):
        self.sender.send_buttons(phone,
                                 f"✅ Found *{student.name}* ({student.roll_no}).\n\n"
                                 f"Do you agree to receive {student.name}'s marks, attendance and academic "
                                 f"updates from {self.s.university_name} on this WhatsApp number?\n\n"
                                 "You can send STOP at any time to unsubscribe.",
                                 [("consent_yes", "Yes, I agree"), ("consent_no", "No")])
        self.db.log(phone, "out", f"[consent request {student.roll_no}]")

    def _receive_consent(self, phone: str, roll: str | None, key: str):
        student = self.db.get_student(roll) if roll else None
        if not student:  # record deleted meanwhile
            self.db.update_session(phone, state="new", pending_roll=None)
            return self._ask_roll(phone, first_time=False)

        if key in YES_WORDS:
            self.db.upsert_link(phone, roll, consent=True)
            self.db.update_session(phone, state="ready", active_roll=roll, pending_roll=None)
            self._text(phone, f"🎉 Linked to *{student.name}* ({self._describe(student)}).")
            return self._menu(phone, student, self.db.linked_students(phone))

        if key in NO_WORDS:
            self.db.delete_link(phone, roll)
            others = self.db.linked_students(phone)
            self.db.update_session(phone, state="ready" if others else "new", pending_roll=None)
            return self._text(phone, "No problem, nothing has been linked. Send *Hi* any time if you change your mind.")

        return self._ask_consent(phone, student)

    # ---------- menu & features ----------
    def _active(self, phone: str, active_roll: str | None, students: list[Student]) -> Student:
        for st in students:
            if st.roll_no == active_roll:
                return st
        self.db.update_session(phone, active_roll=students[0].roll_no)
        return students[0]

    def _menu(self, phone: str, active: Student, students: list[Student]):
        """Ask the parent what they want to see, as buttons they can tap right in the chat."""
        self.sender.send_buttons(phone, f"Viewing: *{active.name}* ({active.roll_no})\n\n"
                                        "What would you like to see?", MAIN_BUTTONS)
        self.db.log(phone, "out", "[menu]")

    def _answer_and_ask(self, phone: str, answer: str):
        """Send the answer with the buttons under it, so the parent is asked what's next every time."""
        self._send_with_buttons(phone, answer, MAIN_BUTTONS)

    def _more_menu(self, phone: str, students: list[Student]):
        rows = []
        if len(students) > 1:
            rows.append(("switch", "👤 Switch student", f"{len(students)} students linked"))
        rows.append(("add", "➕ Add student", "Link a brother or sister"))
        self.sender.send_list(phone, "What would you like to do?", "Choose", rows)
        self.db.log(phone, "out", "[more menu]")

    def _marks(self, phone: str, st: Student):
        """Total for the latest exam first, then ask which subject they want to check."""
        exam, rows = self.db.latest_exam(st.roll_no)
        if not rows:
            return self._answer_and_ask(phone, f"No results have been published for {st.name} yet.")
        got = sum(r["marks"] for r in rows)
        out_of = sum(r["max_marks"] for r in rows)
        total_pct = pct(got, out_of)
        passing = self.s.pass_percent
        lines = [f"📊 *{exam}* — {st.name} ({st.roll_no})", "",
                 f"*Total: {fmt_num(got)}/{fmt_num(out_of)} ({total_pct}%)*" + (" ⚠️" if total_pct < passing else " ✅"),
                 f"{len(rows)} subject{'' if len(rows) == 1 else 's'}"]
        if len(rows) > 1:
            by_pct = sorted(rows, key=lambda r: pct(r["marks"], r["max_marks"]))
            best, worst = by_pct[-1], by_pct[0]
            lines += ["", f"Best: {best['subject']} ({pct(best['marks'], best['max_marks'])}%)",
                      f"Lowest: {worst['subject']} ({pct(worst['marks'], worst['max_marks'])}%)"]
        low = [r["subject"] for r in rows if pct(r["marks"], r["max_marks"]) < passing]
        if low:
            lines += ["", f"⚠️ Below {fmt_num(passing)}% in: {', '.join(low)}"]
        lines += ["", "Which subject would you like to check?"]
        return self._mark_subject_list(phone, st, "\n".join(lines))

    def _mark_subject_list(self, phone: str, st: Student, body: str):
        """List the subjects in the student's latest exam to pick from."""
        exam, rows = self.db.latest_exam(st.roll_no)
        if not rows:
            return self._answer_and_ask(phone, f"No results have been published for {st.name} yet.")
        passing = self.s.pass_percent
        options = [(f"msubj:{r['subject']}", r["subject"],
                    f"⚠️ Below {fmt_num(passing)}%" if pct(r["marks"], r["max_marks"]) < passing else "Tap to see marks")
                   for r in rows[:8]]  # 10-row WhatsApp limit, 2 kept for the rows below
        if len(rows) > 8:
            body += "\n\nYou can also type a subject name."
        options += [("marks_all", "📋 All subjects", "Every subject in one message"),
                    ("menu", "🏠 Main menu", "Attendance and other options")]
        self.sender.send_list(phone, body, "Choose subject", options)
        self.db.log(phone, "out", body)

    def _mark_subject(self, phone: str, st: Student, subject: str):
        """One subject: latest exam marks, plus earlier exams so parents see if it's going up or down."""
        history = self.db.subject_history(st.roll_no, subject.strip())
        if not history:
            return self._marks(phone, st)
        latest, earlier = history[0], history[1:]
        p = pct(latest["marks"], latest["max_marks"])
        passing = self.s.pass_percent
        lines = [f"📊 *{latest['subject']}* — {st.name}", "",
                 f"{latest['exam_name']}: *{fmt_num(latest['marks'])}/{fmt_num(latest['max_marks'])}*",
                 f"*{p}%*" + (f" ⚠️ below {fmt_num(passing)}%" if p < passing else " ✅")]
        if earlier:
            lines += ["", "Earlier exams:"]
            lines += [f"{r['exam_name']}: {fmt_num(r['marks'])}/{fmt_num(r['max_marks'])} "
                      f"({pct(r['marks'], r['max_marks'])}%)" for r in earlier[:5]]
            before = pct(earlier[0]["marks"], earlier[0]["max_marks"])
            if p > before:
                lines.append(f"\n📈 Up from {before}% in {earlier[0]['exam_name']}.")
            elif p < before:
                lines.append(f"\n📉 Down from {before}% in {earlier[0]['exam_name']}.")
            else:
                lines.append(f"\nSame as {earlier[0]['exam_name']}.")
        self.sender.send_buttons(phone, "\n".join(lines) + "\n\nWhat else would you like to see?",
                                 MARK_SUBJECT_BUTTONS)
        self.db.log(phone, "out", "\n".join(lines))

    def _marks_all(self, phone: str, st: Student):
        exam, rows = self.db.latest_exam(st.roll_no)
        if not rows:
            return self._answer_and_ask(phone, f"No results have been published for {st.name} yet.")
        got = sum(r["marks"] for r in rows)
        out_of = sum(r["max_marks"] for r in rows)
        lines = [f"📊 *{exam}*", f"{st.name} ({st.roll_no})", ""]
        lines += [f"{r['subject']}: {fmt_num(r['marks'])}/{fmt_num(r['max_marks'])}" for r in rows]
        lines += ["", f"*Total: {fmt_num(got)}/{fmt_num(out_of)} ({pct(got, out_of)}%)*"]
        return self._answer_and_ask(phone, "\n".join(lines))

    def _attendance(self, phone: str, st: Student):
        """Overall attendance first, then ask which subject they want to check."""
        rows = self.db.attendance(st.roll_no)
        if not rows:
            return self._answer_and_ask(phone, f"Attendance for {st.name} hasn't been uploaded yet.")
        warn = self.s.attendance_warning
        attended = sum(r["attended"] for r in rows)
        total = sum(r["total"] for r in rows)
        overall = pct(attended, total)
        low = [r["subject"] for r in rows if pct(r["attended"], r["total"]) < warn]

        lines = [f"📅 *Attendance* — {st.name} ({st.roll_no})", "",
                 f"*Overall: {overall}%*" + (" ⚠️" if overall < warn else " ✅"),
                 f"{attended} of {total} classes attended across {len(rows)} subjects"]
        if low:
            lines += ["", f"⚠️ Below {fmt_num(warn)}% in: {', '.join(low)}"]
        lines += ["", "Which subject would you like to check?"]
        return self._subject_list(phone, st, "\n".join(lines))

    def _subject_list(self, phone: str, st: Student, body: str):
        """List the student's own subjects (from their attendance records) to pick from."""
        rows = self.db.attendance(st.roll_no)
        if not rows:
            return self._answer_and_ask(phone, f"Attendance for {st.name} hasn't been uploaded yet.")
        warn = self.s.attendance_warning
        # WhatsApp lists hold 10 rows: up to 7 subjects + absent history + all subjects + main menu
        options = [(f"subj:{r['subject']}", r["subject"],
                    "⚠️ Low attendance" if pct(r["attended"], r["total"]) < warn else "Tap to see attendance")
                   for r in rows[:7]]
        if len(rows) > 7:
            body += "\n\nYou can also type a subject name."
        options += [("absences", "🗓️ Absent history", "Dates of missed classes"),
                    ("attendance_all", "📋 All subjects", "Every subject in one message"),
                    ("menu", "🏠 Main menu", "Marks and other options")]
        self.sender.send_list(phone, body, "Choose subject", options)
        self.db.log(phone, "out", body)

    def _attendance_subject_names(self, st: Student) -> list[str]:
        return [r["subject"] for r in self.db.attendance(st.roll_no)]

    def _mark_subject_names(self, st: Student) -> list[str]:
        return self.db.mark_subjects(st.roll_no)

    def _subject(self, phone: str, st: Student, subject: str):
        row = next((r for r in self.db.attendance(st.roll_no)
                    if r["subject"].lower() == subject.strip().lower()), None)
        if not row:
            return self._attendance(phone, st)
        a, t = row["attended"], row["total"]
        p = pct(a, t)
        warn = self.s.attendance_warning
        w = warn / 100
        first = st.name.split()[0]
        lines = [f"📅 *{row['subject']}* — {st.name}", "",
                 f"Attended *{a} of {t}* classes",
                 f"*{p}%*" + (f" ⚠️ below {fmt_num(warn)}%" if p < warn else " ✅")]
        if 0 < w < 1:
            if p < warn:
                need = math.ceil((w * t - a) / (1 - w) - 1e-9)
                lines.append(f"\n{first} needs to attend the next {need} classes in a row to reach {fmt_num(warn)}%.")
            else:
                spare = math.floor(a / w - t + 1e-9)
                lines.append(f"\n{first} can miss up to {spare} more classes and still stay at {fmt_num(warn)}%."
                             if spare > 0 else
                             f"\n{first} can't miss any more classes without going below {fmt_num(warn)}%.")
        missed = self.db.absences(st.roll_no, row["subject"])
        if missed:
            shown = ", ".join(fmt_day(m["date"]) for m in missed[:5])
            more = f" (+{len(missed) - 5} more)" if len(missed) > 5 else ""
            lines.append(f"\n🗓️ Absent on: {shown}{more}")
        self._send_with_buttons(phone, "\n".join(lines), SUBJECT_BUTTONS)

    def _absences(self, phone: str, st: Student, subject: str | None = None):
        """Dates the student missed class, newest first, grouped by day."""
        rows = self.db.absences(st.roll_no, subject)
        what = f" in {subject}" if subject else ""
        if not rows:
            return self._send_with_buttons(phone, f"No absences recorded for {st.name}{what}. ✅", ABSENCE_BUTTONS)
        days: dict[str, list[str]] = {}
        for r in rows:
            label = r["subject"] + (f" ({r['period']})" if r["period"] else "")
            days.setdefault(r["date"], []).append(label)
        title = f"🗓️ *Absent history{what}* — {st.name} ({st.roll_no})"
        lines = [title, "",
                 f"*{len(rows)} class{'' if len(rows) == 1 else 'es'} missed on {len(days)} "
                 f"day{'' if len(days) == 1 else 's'}* since {fmt_day(min(days))}", ""]
        for date, subjects in list(days.items())[:15]:
            lines.append(f"{fmt_day(date)}: {', '.join(subjects)}" if not subject else fmt_day(date))
        if len(days) > 15:
            lines.append(f"…and {len(days) - 15} earlier days")
        self._send_with_buttons(phone, "\n".join(lines), ABSENCE_BUTTONS)

    def _send_with_buttons(self, phone: str, text: str, buttons, ask: str = "What else would you like to see?"):
        """Answer + buttons in one message, or two if it's over WhatsApp's 1024-character limit."""
        if len(text) + len(ask) + 2 <= 1024:
            self.sender.send_buttons(phone, f"{text}\n\n{ask}", buttons)
        else:
            self.sender.send_text(phone, text)
            self.sender.send_buttons(phone, ask, buttons)
        self.db.log(phone, "out", text)

    def _attendance_all(self, phone: str, st: Student):
        rows = self.db.attendance(st.roll_no)
        if not rows:
            return self._answer_and_ask(phone, f"Attendance for {st.name} hasn't been uploaded yet.")
        warn = self.s.attendance_warning
        lines = [f"📅 *Attendance* — {st.name} ({st.roll_no})", ""]
        low = False
        for r in rows:
            p = pct(r["attended"], r["total"])
            flag = " ⚠️" if p < warn else ""
            low |= bool(flag)
            lines.append(f"{r['subject']}: {r['attended']}/{r['total']} ({p}%){flag}")
        attended = sum(r["attended"] for r in rows)
        total = sum(r["total"] for r in rows)
        lines += ["", f"*Overall: {pct(attended, total)}%*"]
        if low:
            lines.append(f"⚠️ = below {fmt_num(warn)}%")
        return self._answer_and_ask(phone, "\n".join(lines))

    def _switch_menu(self, phone: str, active: Student, students: list[Student]):
        if len(students) < 2:
            return self._answer_and_ask(phone, f"Only {active.name} is linked to this number. "
                                               "Choose *☰ More options* then *➕ Add student* to link another.")
        rows = [(f"student:{st.roll_no}", st.name, f"{st.roll_no} · {self._describe(st)}") for st in students]
        self.sender.send_list(phone, "Which student would you like to view?", "Choose student", rows)
        self.db.log(phone, "out", "[switch list]")

    def _switch_to(self, phone: str, roll: str, students: list[Student]):
        chosen = next((st for st in students if st.roll_no == roll), students[0])
        self.db.update_session(phone, active_roll=chosen.roll_no)
        return self._menu(phone, chosen, students)

    # ---------- opt out ----------
    def _opt_out(self, phone: str):
        self.db.update_session(phone, opted_out=1)
        return self._text(phone, "You've been unsubscribed and won't get any more messages from us.\n"
                                 "Send *START* any time to turn updates back on.")

    def _opt_in(self, phone: str):
        self.db.update_session(phone, opted_out=0, state="ready", pending_roll=None)
        students = self.db.linked_students(phone)
        if not students:
            return self._ask_roll(phone, first_time=True)
        self._text(phone, "✅ Updates are back on.")
        return self._menu(phone, self._active(phone, None, students), students)

    # ---------- helpers ----------
    @staticmethod
    def _describe(st: Student) -> str:
        parts = [st.program, f"Sem {st.semester}" if st.semester else ""]
        return ", ".join(p for p in parts if p) or "student"

    def _text(self, phone: str, body: str):
        self.sender.send_text(phone, body)
        self.db.log(phone, "out", body)
