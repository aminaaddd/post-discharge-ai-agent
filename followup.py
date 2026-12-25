"""
followup.py : decide HOW each task is followed, with the rules of knowledge_base.json.

Each task gets a "kind":
  action          -> the patient does it (appointment, care at home)         : button "Done"
  result          -> a test: the patient sends the result (lab, report, MRI)  : button "Add the result"
  weight          -> monitoring of the weight: the patient types it in "Today"
  blood_pressure  -> monitoring of the blood pressure: typed in "Today"
  symptoms        -> monitoring of symptoms: followed with the doctor
  general         -> general follow-up ("Contrôle des FDRCV"): done by the doctor

And we decide if the DOCTOR must clarify the task first (what to do and when):
the report gives no date, or it is a general / symptoms follow-up, and the doctor has not validated it yet.
The app never guesses a date or a frequency: the doctor says it.
"""

RESULT_TYPES = ("test", "pending_result")


def task_words(task):
    """All the words of a task, in lowercase, to look for the rule words."""
    parts = [task.get("description") or "", task.get("description_en") or "", task.get("source_sentence") or ""]
    return " ".join(parts).lower()


# Words that show the task is a VISIT to a doctor (not an exam).
# We look only in the short description written for the patient, not in the long report sentence,
# because the report sentence can talk about an exam AND a visit.
APPOINTMENT_WORDS = ["rendez-vous", "rdv", "consultation", "consulter", "revoir", "revu par",
                     "appointment", "visit", "see the"]


def is_appointment(task):
    """True if the task is a visit to a doctor, like "Rendez-vous avec le cardiologue"."""
    text = ((task.get("description") or "") + " " + (task.get("description_en") or "")).lower()
    return task["type"] == "appointment" or any(word in text for word in APPOINTMENT_WORDS)


def follow_kind(task, kb):
    """The kind of follow-up of a task (see the list at the top of this file)."""
    if is_appointment(task):
        return "action"                                   # a visit: the patient takes the appointment
    if task["type"] in RESULT_TYPES:
        return "result"
    if task["type"] != "monitoring":
        return "action"                                   # appointment, care at home

    rules = kb["follow_up_kinds"]
    words = task_words(task)
    for kind in ["blood_test", "weight", "blood_pressure", "symptoms"]:   # the first list that matches wins
        for rule_word in rules[kind]:
            if rule_word in words:
                return "result" if kind == "blood_test" else kind
    return "general"


def needs_doctor(task, kind):
    """True if the doctor must say what to do and when, before the patient can act."""
    if task["status"] in ("done", "cancelled"):
        return False
    if task.get("confirmed_at"):                          # the doctor already validated it
        return False
    if kind in ("weight", "blood_pressure"):
        return False                                      # a measure is clear: the patient types it in "Today"
    if kind in ("general", "symptoms"):
        return True
    return not task["due_date"]                           # the report gives no date


def requested_measures(tasks, patient, kb):
    """The measures the patient must type in "Today": asked in the report, or asked by the doctor."""
    measures = set()
    for task in tasks:
        if task["status"] in ("done", "cancelled"):
            continue
        kind = follow_kind(task, kb)
        if kind in ("weight", "blood_pressure"):
            measures.add(kind)
    if patient.get("ask_weight"):
        measures.add("weight")
    if patient.get("ask_bp"):
        measures.add("blood_pressure")
    return measures
