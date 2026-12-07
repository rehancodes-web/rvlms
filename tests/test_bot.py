import pytest

from app.bot import Bot
from app.cli import seed_demo
from app.config import Settings
from app.db import Database
from app.whatsapp import RecordingSender

PARENT = "919876543210"      # parent of 21CS045 and 23CS112
OTHER = "919123456780"       # parent of 21ME012
STRANGER = "919000000000"


@pytest.fixture
def env(tmp_path):
    settings = Settings(db_path=str(tmp_path / "t.db"), dry_run=True, university_name="Test Univ")
    db = Database(settings.db_path)
    seed_demo(db, settings)
    sender = RecordingSender()
    return Bot(db, sender, settings), db, sender


def last(sender, to):
    return sender.texts_to(to)[-1]


def link(bot, phone, roll):
    bot.handle(phone, text="hi")
    bot.handle(phone, text=roll)
    bot.handle(phone, choice="consent_yes")


def test_first_message_asks_for_roll(env):
    bot, db, sender = env
    bot.handle(PARENT, text="Hi")
    assert "roll number" in last(sender, PARENT)
    assert db.get_session(PARENT).state == "awaiting_roll"


def test_saying_hi_again_while_asked_for_roll_repeats_question(env):
    bot, db, sender = env
    bot.handle(PARENT, text="Hi")
    bot.handle(PARENT, text="hello")
    assert "roll number" in last(sender, PARENT)
    assert "couldn't link" not in last(sender, PARENT)


def test_wrong_parent_cannot_link_and_gets_same_reply_as_unknown_roll(env):
    bot, db, sender = env
    bot.handle(STRANGER, text="hi")
    bot.handle(STRANGER, text="21CS045")       # real roll, wrong phone
    wrong_phone = last(sender, STRANGER)
    bot.handle(STRANGER, text="99XX999")       # roll that doesn't exist
    unknown = last(sender, STRANGER)
    assert "couldn't link" in wrong_phone
    assert wrong_phone == unknown               # no way to probe which rolls exist
    assert db.linked_students(STRANGER) == []


def test_link_requires_consent_then_shows_menu(env):
    bot, db, sender = env
    bot.handle(PARENT, text="hi")
    bot.handle(PARENT, text=" 21cs045 ")       # spaces / lowercase are fine
    assert "Do you agree" in last(sender, PARENT)
    assert db.linked_students(PARENT) == []    # not linked until YES
    bot.handle(PARENT, choice="consent_yes")
    assert [s.roll_no for s in db.linked_students(PARENT)] == ["21CS045"]
    assert "What would you like to see?" in last(sender, PARENT)


def test_consent_no_links_nothing(env):
    bot, db, sender = env
    bot.handle(PARENT, text="hi")
    bot.handle(PARENT, text="21CS045")
    bot.handle(PARENT, text="no")
    assert db.linked_students(PARENT) == []
    assert "nothing has been linked" in last(sender, PARENT)


def test_marks_shows_total_first_then_asks_subject(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="marks")
    reply = sender.sent[-1]
    body = reply["interactive"]["body"]["text"]
    assert "Sem 5 Internal 2" in body and "Internal 1" not in body
    assert "Total: 115/150 (76.7%)" in body and "3 subjects" in body
    assert "Best: DSA (84.0%)" in body and "Lowest: DBMS (70.0%)" in body
    assert "42/50" not in body                             # subject marks only after they pick
    assert body.index("Total") < body.index("Which subject")
    rows = reply["interactive"]["action"]["sections"][0]["rows"]
    assert [r["id"] for r in rows] == ["msubj:DBMS", "msubj:DSA", "msubj:Maths", "marks_all", "menu"]


def test_picking_a_marks_subject_shows_earlier_exams(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="msubj:DSA")
    msg = last(sender, PARENT)
    assert "Sem 5 Internal 2: *42/50*" in msg and "84.0%" in msg
    assert "Sem 5 Internal 1: 35/50 (70.0%)" in msg
    assert "Up from 70.0% in Sem 5 Internal 1" in msg
    assert "(reply: marks_subjects)" in msg                # asked again


def test_marks_subject_with_one_exam_and_low_score(env):
    bot, db, sender = env
    db.upsert_marks([("21CS045", "Sem 5 Internal 2", "Ethics", 15, 50, 1)])  # older publish time
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, text="ethics marks")
    msg = last(sender, PARENT)
    assert "15/50" in msg and "30.0%" in msg and "below 40%" in msg
    assert "Earlier exams" not in msg
    bot.handle(PARENT, choice="marks")
    assert "Below 40% in: Ethics" in last(sender, PARENT)


def test_marks_all_subjects_and_other_subject(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="marks_all")
    msg = last(sender, PARENT)
    assert "DSA: 42/50" in msg and "Total: 115/150 (76.7%)" in msg
    bot.handle(PARENT, choice="marks_subjects")
    assert "msubj:DSA" in last(sender, PARENT) and "Total" not in last(sender, PARENT)


def test_typed_subject_in_both_asks_marks_or_attendance(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, text="dbms")
    msg = last(sender, PARENT)
    assert "(reply: msubj:DBMS)" in msg and "(reply: subj:DBMS)" in msg
    bot.handle(PARENT, choice="msubj:DBMS")
    assert "35/50" in last(sender, PARENT)


def test_marks_subject_from_another_student_is_not_shown(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="msubj:Thermodynamics")      # Arjun's subject
    assert "29/50" not in last(sender, PARENT)
    assert "Total: 115/150" in last(sender, PARENT)


def test_typed_number_works_like_menu(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, text="1")
    assert "Total:" in last(sender, PARENT)


def test_attendance_shows_overall_first_then_asks_subject(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="attendance")
    reply = sender.sent[-1]
    body = reply["interactive"]["body"]["text"]
    assert "Overall: 83.0%" in body and "78 of 94 classes" in body
    assert "Below 75% in: DBMS" in body
    assert "DSA: 30/32" not in body                       # subject detail only after they pick
    assert body.index("Overall") < body.index("Which subject")
    rows = reply["interactive"]["action"]["sections"][0]["rows"]
    assert [r["id"] for r in rows] == ["subj:DBMS", "subj:DSA", "subj:Maths", "attendance_all", "menu"]


def test_picking_a_subject_low_attendance(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="attendance")
    bot.handle(PARENT, choice="subj:DBMS")
    msg = last(sender, PARENT)
    assert "Attended *20 of 30* classes" in msg and "66.7%" in msg and "below 75%" in msg
    assert "Rahul needs to attend the next 10 classes in a row to reach 75%" in msg   # 30/40 = 75%
    assert "(reply: attendance_subjects)" in msg                                     # asked again


def test_picking_a_subject_good_attendance(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="subj:Maths")
    msg = last(sender, PARENT)
    assert "28 of 32" in msg and "87.5%" in msg
    assert "Rahul can miss up to 5 more classes" in msg                               # 28/37 = 75.7%


def test_other_subject_and_all_subjects(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="attendance_subjects")
    assert "subj:DSA" in last(sender, PARENT) and "Overall" not in last(sender, PARENT)
    bot.handle(PARENT, choice="attendance_all")
    msg = last(sender, PARENT)
    assert "DBMS: 20/30 (66.7%) ⚠️" in msg
    assert "DSA: 30/32 (93.8%)" in msg and "93.8%) ⚠️" not in msg


@pytest.mark.parametrize("typed", ["DBMS attendance", "attendance in dbms pls"])
def test_typed_subject_goes_straight_to_it(env, typed):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, text=typed)
    assert "Attended *20 of 30* classes" in last(sender, PARENT)


def test_subject_from_another_student_is_not_shown(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="subj:Thermodynamics")       # Arjun's subject, not Rahul's
    assert "Thermodynamics" not in last(sender, PARENT)
    assert "Overall" in last(sender, PARENT)


def test_no_data_messages(env):
    bot, db, sender = env
    link(bot, OTHER, "21ME012")
    bot.handle(OTHER, text="attendance")
    assert "hasn't been uploaded" in last(sender, OTHER)


def test_siblings_add_and_switch(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="add")
    bot.handle(PARENT, text="23CS112")
    bot.handle(PARENT, choice="consent_yes")
    assert len(db.linked_students(PARENT)) == 2
    assert db.get_session(PARENT).active_roll == "23CS112"

    bot.handle(PARENT, choice="switch")
    assert "student:21CS045" in last(sender, PARENT)
    bot.handle(PARENT, choice="student:21cs045")
    bot.handle(PARENT, text="marks")
    assert "Rahul Sharma" in last(sender, PARENT)


def test_cannot_switch_to_someone_elses_child(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="student:21ME012")
    bot.handle(PARENT, text="marks")
    assert "Arjun" not in last(sender, PARENT)


def test_cancel_while_adding_returns_to_menu(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, text="add")
    bot.handle(PARENT, text="cancel")
    assert db.get_session(PARENT).state == "ready"
    assert "What would you like to see?" in last(sender, PARENT)


def test_stop_and_start(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, text="STOP")
    assert db.get_session(PARENT).opted_out
    bot.handle(PARENT, text="marks")
    assert "unsubscribed" in last(sender, PARENT)
    bot.handle(PARENT, text="start")
    assert not db.get_session(PARENT).opted_out
    assert "What would you like to see?" in last(sender, PARENT)


def test_phone_number_change_in_records_revokes_access(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    db.upsert_students([("21CS045", "Rahul Sharma", "B.Tech CSE", "5", "919999999999")])
    bot.handle(PARENT, text="marks")
    assert "Rahul" not in last(sender, PARENT)
    assert [s.roll_no for s in db.linked_students(PARENT)] == []


def test_menu_asks_with_buttons(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    menu = sender.sent[-1]
    assert menu["interactive"]["type"] == "button"
    ids = [b["reply"]["id"] for b in menu["interactive"]["action"]["buttons"]]
    assert ids == ["marks", "attendance", "more"]


def test_asks_again_after_every_answer(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    for tap in ("marks", "attendance"):  # overview asks which subject
        bot.handle(PARENT, choice=tap)
        assert "Which subject would you like to check?" in last(sender, PARENT)
    for tap in ("msubj:DSA", "subj:DSA"):  # subject detail asks what else
        bot.handle(PARENT, choice=tap)
        assert "What else would you like to see?" in last(sender, PARENT)


@pytest.mark.parametrize("typed, expected", [
    ("can i see attendance pls", "Attendance"),
    ("show result", "Total:"),
    ("MARKS", "Total:"),
    ("how many classes absent", "Attendance"),
])
def test_understands_typed_requests(env, typed, expected):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, text=typed)
    assert expected in last(sender, PARENT)


def test_more_options_lists_add_and_switch(env):
    bot, db, sender = env
    link(bot, PARENT, "21CS045")
    bot.handle(PARENT, choice="more")
    assert "(reply: add)" in last(sender, PARENT)
    assert "(reply: switch)" not in last(sender, PARENT)   # only one child linked
    bot.handle(PARENT, text="link another child")
    assert db.get_session(PARENT).state == "awaiting_roll"
