"""Chat with the bot in your terminal, no WhatsApp needed.

  py -m app.simulate                    # you are the demo parent 9876543210 (two kids)
  py -m app.simulate --phone 9000000000 # an unregistered number

Type messages like a parent would. To tap a button or list row, type the id shown as (reply: ...).
Type /phone 9123456780 to switch parent, /quit to exit.
"""
import argparse
import os
import sys
import tempfile

from .bot import Bot
from .cli import seed_demo
from .config import Settings
from .db import Database
from .whatsapp import RecordingSender, render, safe_print

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phone", default="9876543210")
    args = p.parse_args()

    db_path = os.path.join(tempfile.gettempdir(), "parent_connect_sim.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    settings = Settings(db_path=db_path, dry_run=True)
    db = Database(db_path)
    seed_demo(db, settings)
    sender = RecordingSender()
    bot = Bot(db, sender, settings)

    phone = args.phone
    print(__doc__)
    print("Demo roll numbers: 21CS045 and 23CS112 (parent 9876543210), 21ME012 (parent 9123456780)\n")
    while True:
        try:
            msg = input(f"\n[{phone}] you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if msg == "/quit":
            break
        if msg.startswith("/phone"):
            phone = msg.split(maxsplit=1)[1] if " " in msg else phone
            continue
        before = len(sender.sent)
        known_ids = {"consent_yes", "consent_no", "marks", "attendance", "more", "switch", "add",
                     "attendance_subjects", "attendance_all", "marks_subjects", "marks_all", "absences", "menu"}
        is_choice = msg in known_ids or msg.lower().startswith(("student:", "subj:", "msubj:"))
        bot.handle(phone, text=None if is_choice else msg, choice=msg if is_choice else None)
        for payload in sender.sent[before:]:
            safe_print("\nbot> " + render(payload).replace("\n", "\n     "))


if __name__ == "__main__":
    main()
