"""
checks.py : the checks of the project. They use the rules of knowledge_base.json.

There are 2 kinds of checks:

1. CHECK OF A NEW REPORT  (check_new_report)
   Right after a report is read, we compare the medicines with the knowledge base.
   Example: a new statin usually comes with a liver or lipid blood test.
   If no such test is in the tasks, we make a "to verify" message for a doctor.
   We NEVER create a task ourselves: a doctor decides.
   extraction.py calls this function by itself.

2. DAILY CHECK  (daily_check)
   Once a day (not every 5 minutes!), we look at all the tasks not done yet:
     - the report does not say when (or how) -> "to clarify" alert to the doctor, nothing to the patient
     - the date is coming    -> reminder to the patient
     - the date is passed    -> "late" alert to the family doctor or the hospital
     - the task has no date  -> we ask the patient, then alert the doctor if the
                                patient did not answer after some days
     - a result file (report, MRI...) is not read by a doctor after some days -> alert the doctor
   Each message is made only once (see check_key in db.save_notification).

How to run the daily check:
  python checks.py                       (today)
  python checks.py --today 2025-06-05    (pretend we are on this day: useful for the demo,
                                          because PARHAF dates are in 2025)

For now, the messages are saved in the "notifications" table and shown on screen.
Sending real SMS needs a paid service: it is a next step.
"""

import argparse
import json
import os
from datetime import date

import db
import followup

KNOWLEDGE_BASE_PATH = os.path.join(db.FOLDER, "knowledge_base.json")


def load_knowledge_base():
    """Read the rules from knowledge_base.json."""
    with open(KNOWLEDGE_BASE_PATH, encoding="utf-8") as f:
        return json.load(f)


def make_message(template, values):
    """Fill a template: "Bonjour {first_name}" + {"first_name": "Gérard"} -> "Bonjour Gérard" """
    return template.format(**values)


def french_date(iso_date):
    """"2025-06-09" -> "09/06/2025" (easier to read for a patient)"""
    if not iso_date:
        return ""
    year, month, day = iso_date[:10].split("-")
    return day + "/" + month + "/" + year


# =====================================================================
# 1. CHECK OF A NEW REPORT (with the knowledge base)
# =====================================================================
def check_new_report(con, stay_id, record, report_text, kb, today=None):
    """Compare the medicines of a new report with the knowledge base.
    Return the list of "to verify" messages made for this report."""
    if today is None:
        today = date.today().isoformat()

    messages = []
    report_lower = report_text.lower()

    # All the words of the tasks found by the AI, in one lowercase text
    tasks_text = ""
    for task in record["tasks"]:
        tasks_text = tasks_text + " " + task["description"] + " " + task["source_sentence"]
    tasks_text = tasks_text.lower()

    # Look at each rule of the knowledge base
    for rule in kb["expected_followups"]:

        # 1. Is there a medicine of this rule, in the right category (new, modified...)?
        medicine_found = None
        for medicine in record["medications"]:
            name = medicine["name"].lower()
            if medicine["category"] not in rule["categories"]:
                continue
            for rule_medicine in rule["medicines"]:
                if rule_medicine in name:
                    medicine_found = medicine["name"]
        if medicine_found is None:
            continue                      # this rule does not concern this patient

        # 2. Is there already a task with one of the check words?
        task_exists = False
        for word in rule["check_words"]:
            if word in tasks_text:
                task_exists = True
        if task_exists:
            continue                      # everything is fine

        # 3. No task. Is the check written somewhere in the report?
        found_word = None
        for word in rule["check_words"]:
            if word in report_lower:
                found_word = word
                break

        # 4. Make the "to verify" message for the doctor
        rule_text = rule["rule"] + " (" + medicine_found + ")"
        if found_word is not None:
            # The report talks about it, but the AI did not make a task: maybe the AI missed it
            template = kb["messages"]["missing_followup_in_report"]
        else:
            # The report does not talk about it at all
            template = kb["messages"]["missing_followup_not_in_report"]
        message = make_message(template, {"rule": rule_text, "found_word": found_word})

        check_key = "missing-" + str(stay_id) + "-" + rule["rule"][:40]
        if db.save_notification(con, stay_id, None, "missing_followup", "family_doctor",
                                message, check_key, today):
            messages.append(message)

    return messages


# =====================================================================
# 2. DAILY CHECK (reminders and late alerts)
# =====================================================================
def daily_check(con, kb, today):
    """Look at every task not done yet, and make the messages of the day.
    Return the list of new messages as (recipient, message)."""
    new_messages = []
    today_date = date.fromisoformat(today)

    for task in db.tasks_to_check(con):
        values = {
            "first_name": task["first_name"] or "",
            "last_name": task["last_name"] or "",
            "patient_id": task["patient_id"],
            "description": task["description"],
            "due_date": french_date(task["due_date"]),
            "discharge_date": french_date(task["discharge_date"]),
        }
        task_id = task["task_id"]
        kind = followup.follow_kind(task, kb)

        # ---------- 0. The doctor must first say what to do and when ----------
        # (no date in the report, or a general follow-up): we alert the DOCTOR, not the patient.
        if followup.needs_doctor(task, kind):
            message = make_message(kb["messages"]["to_clarify"], values)
            key = "to-clarify-" + str(task_id)
            if db.save_notification(con, task["stay_id"], task_id, "to_clarify", "family_doctor",
                                    message, key, today):
                new_messages.append(("family_doctor", message))
            continue

        # Measures and follow-ups done by the doctor: no reminder to the patient for the task itself
        if kind in ("weight", "blood_pressure", "general", "symptoms"):
            continue

        # ---------- A. The task has a date ----------
        if task["due_date"]:
            due = date.fromisoformat(task["due_date"][:10])
            days_left = (due - today_date).days        # positive = in the future, negative = passed

            rules = kb["reminders"].get(task["type"])
            if rules is None:
                continue                                 # unknown type: no rule

            # Reminder to the patient, X days before (only if the task is still "todo").
            # We take the closest reminder day that is not passed yet. Example with [7, 1]:
            #   6 days left -> the "7 days" reminder (even if the check did not run on day 7)
            #   1 day left  -> the "1 day" reminder
            # Each one is sent only once (its key contains the reminder day).
            reminder_day = None
            if task["status"] == "todo" and days_left >= 0:
                for day in sorted(rules["remind_days_before"]):      # smallest first: 1, then 7
                    if days_left <= day:
                        reminder_day = day
                        break
            if reminder_day is not None:
                message = make_message(kb["messages"]["reminder"], values)
                key = "reminder-" + str(task_id) + "-" + str(reminder_day)
                if db.save_notification(con, task["stay_id"], task_id, "reminder", "patient",
                                        message, key, today):
                    new_messages.append(("patient", message))

            # Late: the date passed more than X days ago, and nobody said "done"
            if days_left < 0 and -days_left >= rules["late_after_days"]:
                message = make_message(kb["messages"]["late"], values)
                key = "late-" + str(task_id)
                if db.save_notification(con, task["stay_id"], task_id, "late", rules["alert"],
                                        message, key, today):
                    new_messages.append((rules["alert"], message))

        # ---------- B. The task has no date ----------
        elif task["discharge_date"]:
            discharge = date.fromisoformat(task["discharge_date"])
            days_since_discharge = (today_date - discharge).days
            rules = kb["tasks_without_date"]

            # After X days: ask the patient
            if days_since_discharge >= rules["ask_patient_after_days"]:
                message = make_message(kb["messages"]["ask_patient"], values)
                key = "ask-" + str(task_id)
                if db.save_notification(con, task["stay_id"], task_id, "ask_patient", "patient",
                                        message, key, today):
                    new_messages.append(("patient", message))

            # After Y days: alert the doctor, but ONLY if the patient was asked
            # at least Z days ago and still did not answer "done".
            # (So the patient always has time to answer before the doctor is alerted.)
            question_date = db.notification_date(con, "ask-" + str(task_id))
            patient_had_time = False
            if question_date is not None:
                days_since_question = (today_date - date.fromisoformat(question_date)).days
                patient_had_time = days_since_question >= rules["wait_after_question_days"]

            if days_since_discharge >= rules["alert_after_days"] and patient_had_time:
                message = make_message(kb["messages"]["no_date_late"], values)
                key = "nodate-late-" + str(task_id)
                if db.save_notification(con, task["stay_id"], task_id, "late", rules["alert"],
                                        message, key, today):
                    new_messages.append((rules["alert"], message))

    # ---------- C. Result files nobody has read yet ----------
    # One alert per test, even if the patient sent several files for it
    rules = kb["results"]
    already_alerted = []
    for document in db.unread_documents(con):
        days_waiting = (today_date - date.fromisoformat(document["uploaded_at"])).days
        if document["task_id"] in already_alerted:
            continue
        if days_waiting >= rules["alert_if_not_read_after_days"]:
            already_alerted.append(document["task_id"])
            values = {"first_name": document["first_name"] or "", "last_name": document["last_name"] or "",
                      "patient_id": document["patient_id"], "description": document["description"],
                      "uploaded": french_date(document["uploaded_at"])}
            message = make_message(kb["messages"]["result_unread"], values)
            key = "unread-result-task-" + str(document["task_id"])
            if db.save_notification(con, document["stay_id"], document["task_id"], "late", rules["alert"],
                                    message, key, today):
                new_messages.append((rules["alert"], message))

    return new_messages


def main():
    parser = argparse.ArgumentParser(description="Daily check of the tasks (run it once a day).")
    parser.add_argument("--today", help="pretend today is this date, e.g. 2025-06-05 (for the demo)")
    args = parser.parse_args()

    today = args.today or date.today().isoformat()
    kb = load_knowledge_base()
    con = db.connect()

    print("Daily check for", french_date(today))
    new_messages = daily_check(con, kb, today)
    con.close()

    if len(new_messages) == 0:
        print("Nothing new today.")
    for recipient, message in new_messages:
        print("  To", recipient + ":", message)
    print(len(new_messages), "new message(s) saved in the notifications table.")


if __name__ == "__main__":
    main()
