"""
db.py : everything that reads or writes the database.

This is the ONLY file that talks to the database.
The other files just call its functions, for example:
    con = db.connect()                  -> open the database
    db.save_record(con, record, file)   -> save one report
    db.get_patient_record(con, id)      -> read everything about a patient

We use SQLite: the whole database is one single file, post_discharge.db.
Python already knows SQLite, so there is nothing to install.

Run "python db.py" to create the empty database.
"""

import json          # to save a list as text
import os            # to work with file paths
import random        # to make random patient codes
import sqlite3       # to use the SQLite database
import string        # gives us the letters A-Z and digits 0-9
from datetime import date, timedelta   # to work with dates


# ---------------------------------------------------------------------
# Where the files are
# ---------------------------------------------------------------------
# The folder where this file (db.py) is saved
FOLDER = os.path.dirname(os.path.abspath(__file__))

# The database file and the schema file are in the same folder
DB_PATH = os.path.join(FOLDER, "post_discharge.db")
SCHEMA_PATH = os.path.join(FOLDER, "schema.sql")

# The only status values a task can have
ALLOWED_STATUSES = ["todo", "scheduled", "done", "cancelled"]


# =====================================================================
# 1. Open the database
# =====================================================================
def connect():
    """Open the database. If the tables don't exist yet, create them."""
    con = sqlite3.connect(DB_PATH)

    # With this line, we can read a row like a dictionary: row["name"]
    con.row_factory = sqlite3.Row

    # Ask SQLite to check the links between tables
    # (for example: a stay must belong to a patient that exists)
    con.execute("PRAGMA foreign_keys = ON")

    # Read schema.sql and run it: this creates the 4 tables if needed
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        con.executescript(f.read())

    return con


def new_patient_id():
    """Make a random patient code, like PAT-7F3K-92QD.

    We don't use 1, 2, 3... because then anybody could guess
    the code of another patient."""
    letters_and_digits = string.ascii_uppercase + string.digits
    code = ""
    for i in range(8):
        code = code + random.SystemRandom().choice(letters_and_digits)
    return "PAT-" + code[:4] + "-" + code[4:]


# =====================================================================
# 2. Write in the database
# =====================================================================
def find_patient(con, last_name, first_name):
    """Look for a patient with this name.
    Return his code if he is already in the database, otherwise None."""
    row = con.execute(
        "SELECT patient_id FROM patients "
        "WHERE lower(last_name) = lower(?) AND lower(first_name) = lower(?)",
        (last_name, first_name),
    ).fetchone()
    # The "?" are filled with the values in brackets, in order.
    # We never paste values directly into the SQL text: it is safer.

    if row is None:
        return None
    return row["patient_id"]


def already_imported(con, file_path):
    """Return True if this report file is already in the database.
    This way, we never save the same report twice."""
    file_name = os.path.basename(file_path)     # "folder/report.txt" -> "report.txt"
    row = con.execute("SELECT stay_id FROM stays WHERE source_file = ?", (file_name,)).fetchone()
    return row is not None


def save_record(con, record, file_path):
    """Save one report in the database.

    `record` is a dictionary made by extraction.py. It has 4 parts:
        record["patient"]      -> name, first name, sex
        record["stay"]         -> department, discharge date, reason
        record["medications"]  -> a list of medicines
        record["tasks"]        -> a list of tasks

    Return the patient code and the stay number.
    """
    patient = record["patient"]
    stay = record["stay"]

    # --- Step 1: the patient ---
    # If we already know this patient, we keep his code.
    # If not, we create a new code and add him to the table.
    patient_id = find_patient(con, patient["last_name"], patient["first_name"])
    if patient_id is None:
        patient_id = new_patient_id()
        con.execute(
            "INSERT INTO patients (patient_id, last_name, first_name, sex) VALUES (?, ?, ?, ?)",
            (patient_id, patient["last_name"], patient["first_name"], patient["sex"]),
        )

    # --- Step 2: the stay ---
    cursor = con.execute(
        "INSERT INTO stays (patient_id, department, discharge_date, reason, hospital_phone, doctor_name, "
        "other_doctors, family_doctor, source_file) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (patient_id, stay["department"], stay["discharge_date"], stay["reason"], stay.get("hospital_phone"),
         stay.get("doctor_name"), json.dumps(stay.get("other_doctors", []), ensure_ascii=False),
         stay.get("family_doctor"), os.path.basename(file_path)),
    )
    stay_id = cursor.lastrowid      # the number SQLite just gave to this stay

    # --- Step 3: the medications (one row per medicine) ---
    for med in record["medications"]:
        con.execute(
            "INSERT INTO medications (stay_id, name, dosage, category) VALUES (?, ?, ?, ?)",
            (stay_id, med["name"], med["dosage"], med["category"]),
        )

    # --- Step 4: the tasks (one row per task) ---
    for task in record["tasks"]:
        con.execute(
            "INSERT INTO tasks (stay_id, type, description, description_en, due_date, due_text, source_sentence) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (stay_id, task["type"], task["description"], task.get("description_en"), task["due_date"],
             task["due_text"], task["source_sentence"]),
        )

    # Nothing is really saved until we call commit()
    con.commit()
    return patient_id, stay_id


def update_task_status(con, task_id, new_status):
    """Change the status of a task, for example "todo" -> "done".
    Only do this after a real person confirmed it."""
    if new_status not in ALLOWED_STATUSES:
        raise ValueError("Unknown status: " + new_status + ". Allowed: " + ", ".join(ALLOWED_STATUSES))

    cursor = con.execute("UPDATE tasks SET status = ? WHERE task_id = ?", (new_status, task_id))
    if cursor.rowcount == 0:        # no row was changed: this task does not exist
        raise ValueError("Task " + str(task_id) + " not found")
    con.commit()


# =====================================================================
# 3. Read from the database
# =====================================================================
def get_patient_record(con, patient_id):
    """Get everything about the LAST stay of a patient:
    the patient, the stay, the medications and the tasks.
    This is what the patient app will show."""
    patient = con.execute("SELECT * FROM patients WHERE patient_id = ?", (patient_id,)).fetchone()
    if patient is None:
        return None     # unknown patient

    # The most recent stay (sorted by discharge date, newest first, keep only 1)
    stay = con.execute(
        "SELECT * FROM stays WHERE patient_id = ? ORDER BY discharge_date DESC, stay_id DESC LIMIT 1",
        (patient_id,),
    ).fetchone()

    result = {"patient": dict(patient), "stay": None, "medications": [], "tasks": []}
    if stay is None:
        return result

    result["stay"] = dict(stay)

    for row in con.execute("SELECT name, dosage, category FROM medications WHERE stay_id = ?",
                           (stay["stay_id"],)):
        result["medications"].append(dict(row))

    for row in con.execute("SELECT * FROM tasks WHERE stay_id = ? ORDER BY task_id",
                           (stay["stay_id"],)):
        result["tasks"].append(dict(row))

    return result


def upcoming_reminders(con, days=7, today=None):
    """Find the tasks still "todo" whose date is in the next `days` days.
    These are the reminders to send to the patients."""
    if today is None:
        start = date.today()
    else:
        start = date.fromisoformat(today)     # "2025-04-01" -> a real date
    end = start + timedelta(days=days)

    rows = con.execute(
        "SELECT tasks.*, patients.first_name, patients.last_name, patients.phone "
        "FROM tasks "
        "JOIN stays ON stays.stay_id = tasks.stay_id "              # task -> its stay
        "JOIN patients ON patients.patient_id = stays.patient_id "  # stay -> its patient
        "WHERE tasks.status = 'todo' AND tasks.due_date BETWEEN ? AND ? "
        "ORDER BY tasks.due_date",
        (start.isoformat(), end.isoformat()),
    )

    reminders = []
    for row in rows:
        reminders.append(dict(row))
    return reminders


# =====================================================================
# 4. Notifications (used by checks.py)
# =====================================================================
def save_notification(con, stay_id, task_id, kind, recipient, message, check_key, today):
    """Save a message, but ONLY if the same message was not made before.
    Return True if it is new, False if it already existed.

    check_key is a code for this exact message, for example "reminder-12-7"
    (reminder for task 12, 7 days before). The column is UNIQUE, so
    "INSERT OR IGNORE" simply does nothing if this code is already there."""
    cursor = con.execute(
        "INSERT OR IGNORE INTO notifications "
        "(stay_id, task_id, kind, recipient, message, check_key, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (stay_id, task_id, kind, recipient, message, check_key, today),
    )
    con.commit()
    return cursor.rowcount == 1        # 1 row added = new message, 0 = already there


def notification_date(con, check_key):
    """The day a message was made (e.g. "2025-06-02"), or None if it was never made."""
    row = con.execute("SELECT created_at FROM notifications WHERE check_key = ?", (check_key,)).fetchone()
    if row is None:
        return None
    return row["created_at"]


def tasks_to_check(con):
    """All the tasks that are not finished yet (todo or scheduled),
    with the patient's name and the discharge date."""
    rows = con.execute(
        "SELECT tasks.*, stays.discharge_date, "
        "       patients.patient_id, patients.first_name, patients.last_name, patients.phone "
        "FROM tasks "
        "JOIN stays ON stays.stay_id = tasks.stay_id "
        "JOIN patients ON patients.patient_id = stays.patient_id "
        "WHERE tasks.status IN ('todo', 'scheduled') "
        "ORDER BY tasks.task_id"
    )
    tasks = []
    for row in rows:
        tasks.append(dict(row))
    return tasks


# =====================================================================
# 5. For the patient app (app.py)
# =====================================================================
def list_patients(con):
    """All the patients, with their last discharge date. (For the demo page.)"""
    rows = con.execute(
        "SELECT patients.*, MAX(stays.discharge_date) AS discharge_date, stays.department, stays.source_file "
        "FROM patients JOIN stays ON stays.patient_id = patients.patient_id "
        "GROUP BY patients.patient_id ORDER BY patients.last_name"
    )
    patients = []
    for row in rows:
        patients.append(dict(row))
    return patients


def patient_messages(con, patient_id):
    """The messages made for the PATIENT by checks.py, newest first.
    We also take the task (description and date), so the app can write the message
    again in the patient's language (French or English)."""
    rows = con.execute(
        "SELECT notifications.*, tasks.description, tasks.description_en, tasks.due_date FROM notifications "
        "JOIN stays ON stays.stay_id = notifications.stay_id "
        "LEFT JOIN tasks ON tasks.task_id = notifications.task_id "
        "WHERE stays.patient_id = ? AND notifications.recipient = 'patient' "
        "ORDER BY notifications.created_at DESC, notifications.notification_id DESC",
        (patient_id,),
    )
    messages = []
    for row in rows:
        messages.append(dict(row))
    return messages


def save_daily_check(con, patient_id, day, feeling, weight_kg, systolic, diastolic, note):
    """Save the daily check of a patient."""
    con.execute(
        "INSERT INTO daily_checks (patient_id, day, feeling, weight_kg, systolic, diastolic, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (patient_id, day, feeling, weight_kg, systolic, diastolic, note),
    )
    con.commit()


def list_daily_checks(con, patient_id, how_many=7):
    """The last daily checks of a patient, newest first."""
    rows = con.execute(
        "SELECT * FROM daily_checks WHERE patient_id = ? ORDER BY day DESC, check_id DESC LIMIT ?",
        (patient_id, how_many),
    )
    checks = []
    for row in rows:
        checks.append(dict(row))
    return checks


def save_measure(con, patient_id, day, kind, value, value2=None):
    """Save a weight (kind "weight") or a blood pressure (kind "blood_pressure")."""
    con.execute("INSERT INTO measures (patient_id, day, kind, value, value2) VALUES (?, ?, ?, ?, ?)",
                (patient_id, day, kind, value, value2))
    con.commit()


def list_measures(con, patient_id, kind, how_many=7):
    """The last measures of one kind, OLDEST first (to draw a small chart from left to right)."""
    rows = con.execute(
        "SELECT * FROM measures WHERE patient_id = ? AND kind = ? ORDER BY day DESC, measure_id DESC LIMIT ?",
        (patient_id, kind, how_many),
    )
    measures = []
    for row in rows:
        measures.append(dict(row))
    measures.reverse()                  # oldest first
    return measures


def save_chat_message(con, patient_id, sender, text, day):
    """Save one message of the chat between the patient and the doctor."""
    con.execute("INSERT INTO chat_messages (patient_id, sender, text, sent_at) VALUES (?, ?, ?, ?)",
                (patient_id, sender, text, day))
    con.commit()


def list_chat_messages(con, patient_id):
    """All the messages between the patient and the doctor, oldest first (like a chat)."""
    rows = con.execute("SELECT * FROM chat_messages WHERE patient_id = ? ORDER BY message_id", (patient_id,))
    messages = []
    for row in rows:
        messages.append(dict(row))
    return messages


def save_document(con, task_id, patient_id, stored_name, original_name, kind, preview_name, day):
    """Remember a result file sent for a task."""
    con.execute(
        "INSERT INTO documents (task_id, patient_id, stored_name, original_name, kind, preview_name, uploaded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (task_id, patient_id, stored_name, original_name, kind, preview_name, day),
    )
    con.commit()


def list_documents(con, patient_id):
    """All the result files of a patient, with the name of their task, newest first."""
    rows = con.execute(
        "SELECT documents.*, tasks.description, tasks.description_en, tasks.type FROM documents "
        "JOIN tasks ON tasks.task_id = documents.task_id "
        "WHERE documents.patient_id = ? ORDER BY documents.document_id DESC",
        (patient_id,),
    )
    documents = []
    for row in rows:
        documents.append(dict(row))
    return documents


def get_document(con, document_id):
    row = con.execute("SELECT * FROM documents WHERE document_id = ?", (document_id,)).fetchone()
    return dict(row) if row else None


def mark_document_read(con, document_id, day):
    """The doctor pressed "Read"."""
    con.execute("UPDATE documents SET read_at = ? WHERE document_id = ?", (day, document_id))
    con.commit()


def unread_documents(con):
    """All the result files nobody has read yet (for checks.py), with the patient's name."""
    rows = con.execute(
        "SELECT documents.*, tasks.description, tasks.stay_id, patients.first_name, patients.last_name "
        "FROM documents JOIN tasks ON tasks.task_id = documents.task_id "
        "JOIN patients ON patients.patient_id = documents.patient_id "
        "WHERE documents.read_at IS NULL"
    )
    documents = []
    for row in rows:
        documents.append(dict(row))
    return documents


def clarify_task(con, task_id, due_date, frequency, instructions, day):
    """The doctor says what to do and when. The task becomes "validated by the doctor"."""
    con.execute("UPDATE tasks SET due_date = ?, frequency = ?, instructions = ?, confirmed_at = ? WHERE task_id = ?",
                (due_date, frequency, instructions, day, task_id))
    con.commit()


def set_measures_asked(con, patient_id, ask_weight, ask_bp):
    """The doctor chooses which measures the patient types every day."""
    con.execute("UPDATE patients SET ask_weight = ?, ask_bp = ? WHERE patient_id = ?",
                (1 if ask_weight else 0, 1 if ask_bp else 0, patient_id))
    con.commit()


def set_contact(con, patient_id, name, phone):
    """The close person (family, friend) the patient can warn in one tap in an emergency."""
    con.execute("UPDATE patients SET contact_name = ?, contact_phone = ? WHERE patient_id = ?",
                (name or None, phone or None, patient_id))
    con.commit()


# =====================================================================
# 6. The journal of the coordinator agent (agent.py)
# =====================================================================
def save_agent_action(con, patient_id, task_id, action, reason, source, status, day, action_key):
    """Write an action of the agent in the journal. Return False if the same action was already done
    recently (same action_key): then the agent does not do it again."""
    cursor = con.execute(
        "INSERT OR IGNORE INTO agent_actions (patient_id, task_id, action, reason, source, status, created_at, action_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (patient_id, task_id, action, reason, source, status, day, action_key),
    )
    con.commit()
    return cursor.rowcount == 1


def list_agent_actions(con, patient_id):
    """The journal of the agent for one patient, newest first, with the name of the task."""
    rows = con.execute(
        "SELECT agent_actions.*, tasks.description, tasks.description_en, tasks.due_date FROM agent_actions "
        "LEFT JOIN tasks ON tasks.task_id = agent_actions.task_id "
        "WHERE agent_actions.patient_id = ? ORDER BY agent_actions.action_id DESC",
        (patient_id,),
    )
    actions = []
    for row in rows:
        actions.append(dict(row))
    return actions


def decide_agent_action(con, action_id, patient_id, status, day):
    """The doctor approves or ignores a proposal of the agent. Return the action, or None."""
    row = con.execute("SELECT * FROM agent_actions WHERE action_id = ? AND patient_id = ? AND status = 'proposed'",
                      (action_id, patient_id)).fetchone()
    if row is None:
        return None
    con.execute("UPDATE agent_actions SET status = ?, decided_at = ? WHERE action_id = ?", (status, day, action_id))
    con.commit()
    return dict(row)


def task_belongs_to_patient(con, task_id, patient_id):
    """True if this task belongs to this patient (so a patient can't change another patient's task)."""
    row = con.execute(
        "SELECT tasks.task_id FROM tasks JOIN stays ON stays.stay_id = tasks.stay_id "
        "WHERE tasks.task_id = ? AND stays.patient_id = ?",
        (task_id, patient_id),
    ).fetchone()
    return row is not None


# =====================================================================
# Run "python db.py" to create the empty database
# =====================================================================
if __name__ == "__main__":
    con = connect()
    print("Database ready:", DB_PATH)

    tables = con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    names = []
    for row in tables:
        names.append(row["name"])
    print("Tables:", ", ".join(names))
    con.close()
