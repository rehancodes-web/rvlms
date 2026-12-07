# rvlms: parent connect on whatsapp

a whatsapp bot for the university so parents can check marks and attendance in a chat, same idea as booking metro tickets on whatsapp

parents message first and the bot only replies. that way almost everything goes out inside meta's free 24 hour reply window and only one template ever needs approval, which is the results announcement

## how it works for a parent

1. parent sends "hi"
2. bot asks for the roll number
3. bot checks that the parent's whatsapp number is the parent mobile number in college records, and if it doesnt match it gives the same "couldnt link" reply whether the roll number exists or not, so nobody can guess roll numbers
4. parent taps "yes, i agree" to get updates (consent gets saved)
5. after that the bot asks what they want to see with buttons for marks, attendance and more options (switch student, add student), and it asks again after every answer. typing stuff like "attendance pls" or "show result" works too
6. attendance shows the overall % first and which subjects are under 75%, then lists that student's own subjects to pick from. picking one shows classes attended out of total and how many classes in a row they need to get back to 75%, or how many they can still miss
7. marks works the same way: the total for the latest exam first with the best and lowest subject and anything under 40%, then the subjects from that exam to pick from. picking one shows the marks plus the earlier exams in that subject and whether its gone up or down
8. typing a subject name on its own asks if they want marks or attendance for it
9. absent history lists the exact days they missed class, newest first, with the subjects missed each day. its under the attendance list, and each subject in attendance also shows its last 5 absent dates. typing "absent", "missed classes" or "dbms absent" works too

parents with two kids at the college can link both and switch between them. STOP unsubscribes and START turns it back on

when results come out staff run one command and every linked parent gets the approved template. they tap "view marks" or reply MARKS and the marks come back in the chat

## setup

needs python 3.10 or newer

```powershell
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

### try it without whatsapp

```powershell
py -m app.simulate
```

you chat as the demo parent 9876543210 who has two kids (21CS045 and 23CS112). to tap a button type the id it shows in brackets, like `consent_yes` or `marks`

### run the tests

```powershell
py -m pytest
```

## loading the data

the college gives 4 csv files, which can be exported straight from excel or the erp

| file | columns |
|---|---|
| students | roll_no, name, program, semester, parent_phone |
| marks | roll_no, exam_name, subject, marks, max_marks |
| attendance | roll_no, subject, attended, total |
| absences | roll_no, date, subject, period (period is optional), one row per missed class |

there are examples in `samples/`. phone numbers can be written as `9876543210`, `09876543210` or `+91 98765 43210`, and dates as `2026-12-04`, `04-12-2026` or `04/12/2026`

```powershell
py -m app.cli import-students samples\students.csv
py -m app.cli import-marks samples\marks.csv
py -m app.cli import-attendance samples\attendance.csv
py -m app.cli import-absences samples\absences.csv
py -m app.cli notify "Sem 5 Internal 2"
```

importing the same exam again just updates it. if a student's parent_phone changes in the records the old number loses access straight away

## going live

1. set up the whatsapp business account under the university's own meta business manager (verified with the university's documents and domain), or go through a provider like interakt, aisensy or wati
2. submit one **utility** template called `results_published` (language `en`):
   ```
   Results for {{1}} ({{2}}) have been published.
   Reply MARKS or tap below to view them.
   ```
   with one quick reply button: `View marks`. {{1}} is the student's name and {{2}} is the exam name
3. fill in `.env`: `WA_PHONE_NUMBER_ID`, `WA_ACCESS_TOKEN` (permanent system user token), `WA_APP_SECRET`, `WA_VERIFY_TOKEN`, and set `DRY_RUN=0`
4. run the server somewhere with https:
   ```powershell
   uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000
   ```
5. in the meta app go to whatsapp > configuration, set the webhook url to `https://<your-domain>/webhook`, paste the same verify token and subscribe to `messages`

with `WA_APP_SECRET` set, any webhook call without meta's signature gets rejected

## files

- `app/bot.py` has the conversation (linking, consent, menu, marks, attendance, siblings, stop)
- `app/main.py` is the webhook server
- `app/whatsapp.py` reads meta's webhook format and sends messages
- `app/db.py` is the sqlite database
- `app/cli.py` has the csv imports and the results announcement
- `app/simulate.py` is the terminal chat for testing

## not done yet

- exam schedule and fee reminders in the menu
- older exams (right now it only shows the latest one)
- hindi and other languages
- a web page for staff to upload the csv files instead of running commands
