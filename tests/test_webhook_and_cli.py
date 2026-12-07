import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.cli import import_marks, import_students, notify, seed_demo
from app.config import Settings
from app.db import Database
from app.main import create_app
from app.whatsapp import RecordingSender

SECRET = "test-secret"


def text_payload(phone, body, msg_id):
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {
        "messaging_product": "whatsapp",
        "messages": [{"from": phone, "id": msg_id, "type": "text", "text": {"body": body}}]}}]}]}


def list_reply_payload(phone, row_id, msg_id):
    return {"entry": [{"changes": [{"value": {"messages": [{
        "from": phone, "id": msg_id, "type": "interactive",
        "interactive": {"type": "list_reply", "list_reply": {"id": row_id, "title": "x"}}}]}}]}]}


def sign(raw: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()


@pytest.fixture
def env(tmp_path):
    settings = Settings(db_path=str(tmp_path / "t.db"), dry_run=True, verify_token="vt", app_secret=SECRET)
    db = Database(settings.db_path)
    seed_demo(db, settings)
    sender = RecordingSender()
    client = TestClient(create_app(settings, db, sender))
    return client, db, sender, settings


def post(client, payload, signed=True):
    raw = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if signed:
        headers["X-Hub-Signature-256"] = sign(raw)
    return client.post("/webhook", content=raw, headers=headers)


def test_webhook_verification(env):
    client, *_ = env
    ok = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "123"})
    assert ok.status_code == 200 and ok.text == "123"
    bad = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"})
    assert bad.status_code == 403


def test_unsigned_or_forged_requests_rejected(env):
    client, db, sender, _ = env
    assert post(client, text_payload("919876543210", "hi", "m1"), signed=False).status_code == 403
    raw = json.dumps(text_payload("919876543210", "hi", "m1")).encode()
    r = client.post("/webhook", content=raw, headers={"X-Hub-Signature-256": "sha256=deadbeef"})
    assert r.status_code == 403
    assert sender.sent == []


def test_full_flow_through_webhook(env):
    client, db, sender, _ = env
    p = "919876543210"
    assert post(client, text_payload(p, "Hi", "m1")).status_code == 200
    post(client, text_payload(p, "21CS045", "m2"))
    post(client, text_payload(p, "yes", "m3"))
    post(client, list_reply_payload(p, "marks", "m4"))
    assert "Total: 115/150" in sender.texts_to(p)[-1]


def test_duplicate_deliveries_handled_once(env):
    client, db, sender, _ = env
    post(client, text_payload("919876543210", "hi", "dup"))
    post(client, text_payload("919876543210", "hi", "dup"))
    assert len(sender.sent) == 1


def test_status_callbacks_ignored(env):
    client, db, sender, _ = env
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x", "status": "read"}]}}]}]}
    assert post(client, payload).status_code == 200
    assert sender.sent == []


def test_csv_import_and_notify_only_consented_parents(env, tmp_path):
    client, db, sender, settings = env
    students = tmp_path / "s.csv"
    students.write_text("roll_no,name,program,semester,parent_phone\n"
                        "22EE001,Priya Nair,B.Tech EEE,3,+91 98450 00001\n"
                        "22EE002,Karan Mehta,B.Tech EEE,3,09845000002\n", encoding="utf-8-sig")
    marks = tmp_path / "m.csv"
    marks.write_text("roll_no,exam_name,subject,marks,max_marks\n"
                     "22ee001,Sem 3 Mid,Circuits,40,50\n"
                     "22EE002,Sem 3 Mid,Circuits,33,50\n", encoding="utf-8")
    assert import_students(db, settings, str(students)) == 2
    assert import_marks(db, str(marks)) == 2
    assert db.get_student("22EE002").parent_phone == "919845000002"

    # Only Priya's parent links and consents
    for i, body in enumerate(["hi", "22EE001", "yes"]):
        post(client, text_payload("919845000001", body, f"p{i}"))
    sender.sent.clear()

    sent, failed = notify(db, settings, sender, "Sem 3 Mid")
    assert (sent, failed) == (1, 0)
    t = sender.sent[0]
    assert t["to"] == "919845000001" and t["type"] == "template"
    assert [x["text"] for x in t["template"]["components"][0]["parameters"]] == ["Priya Nair", "Sem 3 Mid"]

    # Parent taps the template's "View marks" quick-reply button
    payload = {"entry": [{"changes": [{"value": {"messages": [{
        "from": "919845000001", "id": "b1", "type": "button",
        "button": {"text": "View marks", "payload": "View marks"}}]}}]}]}
    post(client, payload)
    reply = sender.texts_to("919845000001")[-1]
    assert "Sem 3 Mid" in reply and "Total: 40/50 (80.0%)" in reply and "1 subject\n" in reply
    assert "(reply: msubj:Circuits)" in reply


def test_bad_marks_csv_rejected(env, tmp_path):
    _, db, _, _ = env
    bad = tmp_path / "bad.csv"
    bad.write_text("roll_no,exam_name,subject,marks,max_marks\n21CS045,X,Maths,60,50\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        import_marks(db, str(bad))


def test_absences_csv_accepts_indian_date_formats(env, tmp_path):
    from app.cli import import_absences
    _, db, _, _ = env
    f = tmp_path / "a.csv"
    f.write_text("roll_no,date,subject,period\n"
                 "21me012,05-12-2026,Thermodynamics,P3\n"
                 "21ME012,2026-12-01,Thermodynamics,\n"
                 "21ME012,28/11/2026,Workshop,P1\n"
                 "21ME012,28/11/2026,Workshop,P1\n", encoding="utf-8-sig")   # duplicate row ignored
    assert import_absences(db, str(f)) == 4
    rows = db.absences("21ME012")
    assert [(r["date"], r["subject"], r["period"]) for r in rows] == [
        ("2026-12-05", "Thermodynamics", "P3"), ("2026-12-01", "Thermodynamics", ""), ("2026-11-28", "Workshop", "P1")]


def test_absences_csv_bad_date_rejected(env, tmp_path):
    from app.cli import import_absences
    _, db, _, _ = env
    f = tmp_path / "a.csv"
    f.write_text("roll_no,date,subject\n21ME012,yesterday,Workshop\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        import_absences(db, str(f))
