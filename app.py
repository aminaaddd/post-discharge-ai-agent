"""
app.py : the patient app (a small website made with Flask), in French and English.

5 tabs, in a menu at the bottom of the screen:
  1. To do      -> what to do first, the daily measures (weight, blood pressure),
                   "How are you?", then the other tasks with a button "I did it"
  2. Calendar   -> the month, with the days to remember + "Add to my calendar" (.ics file)
  3. Messages   -> the doctor's messages (+ the assistant's reminders). The patient does not type:
                   he answers with 3 buttons ("Understood", "I can't get an appointment", "Please call me")
                   and a red "Urgent help" button shows who to call.
  4. Medicines  -> each medicine with a picture of its form and the times of day
  5. Numbers    -> the hospital and the national health numbers (15, 112...)

On a test task, the patient can add the RESULT (radiology report, photo, MRI or X-ray images),
and open a MAP of the closest labs or imaging centers (official FINESS data).
"Scan my report" (/scan): the camera finds the sheet, the app reads it and lists the tasks.
There is also a small "doctor" page (/doctor/<patient>): the doctor answers the chat and sees
the "results to read", then presses "Read" (demo).

The app only SHOWS what is in the database and SAVES what the patient types.
It never gives medical advice and never interprets the measures.

Languages: words of the app -> translations.json ; task names -> written by the AI in FR and EN ;
doses, times, departments -> english.py (fixed word lists, a dose can never change).

How to run it:  pip install flask   then   python app.py   then open http://127.0.0.1:5000
DEMO: the PARHAF reports are dated 2025: choose the demo day on the home page.
IMPORTANT: this is a demo, there is no login. A real app needs a secure login for each patient.
"""

import calendar
import json
import os
import re
import threading
import time
from datetime import date, timedelta

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_from_directory, url_for
from markupsafe import Markup, escape
from werkzeug.exceptions import RequestEntityTooLarge

import db
import documents
import english
import extraction
import finess
import followup
import llm_extractor
import official_sources as official
import scan

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = (documents.MAX_SIZE_MB + 1) * 1024 * 1024    # refuse very big files


LANGUAGES = ["fr", "en"]

# What the patient can look for on the map (he chooses: nothing is proposed by itself)
PILL_COLORS = ["blue", "coral", "mint", "lilac", "orange", "white"]
MAP_KINDS = {"lab": "🧪", "imaging": "🩻", "pharmacy": "💊", "hospital": "🏥"}

# The patient does not write to the doctor... EXCEPT when it is urgent: then 3 ready sentences.
# The French text is SAVED (the doctor reads French); the app shows it in the patient's language.
URGENT_REASONS = {
    "worse":    {"fr": "🔴 URGENT : je me sens moins bien.", "en": "🔴 URGENT: I feel worse."},
    "medicine": {"fr": "🔴 URGENT : problème avec un médicament.", "en": "🔴 URGENT: a problem with a medicine."},
    "call_me":  {"fr": "🔴 URGENT : merci de me rappeler vite.", "en": "🔴 URGENT: please call me back soon."},
}
TABS = ["todo", "calendar", "messages", "medicines", "numbers"]
FEELINGS = ["good", "okay", "bad"]


def load_json(file_name):
    with open(os.path.join(db.FOLDER, file_name), encoding="utf-8") as f:
        return json.load(f)


TEXTS = load_json("translations.json")      # all the words of the app
CONTACTS = load_json("contacts.json")       # national health numbers
KB = load_json("knowledge_base.json")       # the rules written by people (kinds of follow-up...)


# =====================================================================
# Small helpers
# =====================================================================
def get_lang():
    """The language chosen by the patient: ?lang=en or ?lang=fr (English by default)."""
    lang = request.values.get("lang", "en")
    return lang if lang in LANGUAGES else "en"


def get_today():
    """The day of the demo: ?today=2025-06-02, otherwise the real today."""
    try:
        return date.fromisoformat(request.values.get("today", "")).isoformat()
    except ValueError:
        return date.today().isoformat()


def nice_date(iso_date, lang):
    """"2025-06-09" -> "09/06/2025" in French, "9 June 2025" in English"""
    if not iso_date:
        return ""
    year, month, day = iso_date[:10].split("-")
    if lang == "en":
        return str(int(day)) + " " + TEXTS["en"]["months"][int(month) - 1] + " " + year
    return day + "/" + month + "/" + year


def task_name(task, lang):
    """The name of a task in the patient's language."""
    if lang == "en" and task.get("description_en"):
        return task["description_en"]
    return task["description"]


def when_text(task, today, t, lang, short=False):
    """Say WHEN in simple words. short=True: without the date (the calendar page shows it)."""
    if followup.needs_doctor(task, followup.follow_kind(task, KB)):
        return t["to_clarify_patient"]                    # we never guess: the doctor will say
    frequency = t["frequencies"].get(task.get("frequency") or "", "")
    if frequency and task.get("frequency") != "once":
        frequency = " · " + frequency
    else:
        frequency = ""
    if not task["due_date"]:
        if task.get("confirmed_at"):
            return t["no_date"] + frequency
        if not task["due_text"]:
            return t["no_date"]
        if lang == "en":
            words = english.translate_time(task["due_text"])
            return t["when_text"].format(text=words) if words else t["no_date"]
        return t["when_text"].format(text=task["due_text"])

    days_left = (date.fromisoformat(task["due_date"][:10]) - date.fromisoformat(today)).days
    on_date = t["on_date"].format(date=nice_date(task["due_date"], lang))
    if task["status"] in ("done", "cancelled"):
        return on_date
    if days_left > 1:
        text = t["in_days"].format(n=days_left) if short else t["in_days"].format(n=days_left) + ", " + on_date
    elif days_left == 1:
        text = t["tomorrow"] if short else t["tomorrow"] + ", " + on_date
    elif days_left == 0:
        text = t["today"]
    else:
        text = t["overdue"].format(n=-days_left)
    return text + frequency


def to_number(text, whole=False):
    """Turn what the patient typed into a number, or None. "72,5" -> 72.5"""
    text = (text or "").strip().replace(",", ".")
    try:
        return int(float(text)) if whole else float(text)
    except ValueError:
        return None


def number_text(value, lang):
    """81.5 -> "81,5" in French, "81.5" in English ; 130.0 -> "130" """
    if value is None:
        return ""
    text = str(int(value)) if float(value).is_integer() else str(value)
    return text.replace(".", ",") if lang == "fr" else text


# ---------- medicines: the form (for the picture) and the times of day ----------
def medicine_form(name, dosage):
    """Guess the form of a medicine from its words: tablet, capsule, patch, sachet, injection, drops, syrup, inhaler."""
    text = (name + " " + (dosage or "")).lower()
    rules = [("patch", r"patch"), ("sachet", r"sachet"), ("capsule", r"g[ée]lule"),
             ("injection", r"inject|sous-cut|stylo|\bui\b|unit[ée]s?\b|insuline"),
             ("drops", r"collyre|goutte"), ("syrup", r"sirop"), ("inhaler", r"inhal|bouff[ée]e|spray")]
    for form, pattern in rules:
        if re.search(pattern, text):
            return form
    return "tablet"


def times_of_day(dosage):
    """Which times of the day are WRITTEN in the dose: morning, noon, evening, bedtime, as needed.
    We only read the words, we never guess."""
    text = (dosage or "").lower()
    times = []
    if re.search(r"\bmatin\b|\bmorning\b|three times a day|twice a day|once a day|\bdaily\b", text):
        times.append("morning")
    if re.search(r"\bmidi\b|\bnoon\b|\blunch\b|three times a day", text):
        times.append("noon")
    if re.search(r"\bsoir\b|\bevening\b|three times a day|twice a day", text):
        times.append("evening")
    if re.search(r"coucher|bedtime|at night", text):
        times.append("bedtime")
    if re.search(r"si besoin|\bsb\b|si douleur|as needed|if needed|when needed", text):
        times.append("as_needed")
    return times


# ---------- calendar ----------
def month_grid(year, month, task_days, today):
    """The weeks of a month, Monday first. Each day = {"day": 9, "iso": "2025-06-09", "has_task": True...}
    Days of the other months are None (empty boxes)."""
    weeks = []
    for week in calendar.Calendar(firstweekday=0).monthdayscalendar(year, month):
        row = []
        for day in week:
            if day == 0:
                row.append(None)
            else:
                iso = date(year, month, day).isoformat()
                row.append({"day": day, "iso": iso, "has_task": iso in task_days, "is_today": iso == today})
        weeks.append(row)
    return weeks


def tasks_with_words(record, today, t, lang):
    """Add the words to show to each task (name, type, when...)."""
    for task in record["tasks"]:
        task["name"] = task_name(task, lang)
        # A visit to a doctor is shown as "Rendez-vous", even if the AI wrote another type
        shown_type = "appointment" if followup.is_appointment(task) else task["type"]
        task["type_word"] = t["types"].get(shown_type, shown_type)
        task["kind"] = followup.follow_kind(task, KB)                   # how it is followed (followup.py)
        task["to_clarify"] = followup.needs_doctor(task, task["kind"])  # the doctor must say what and when
        task["can_add_result"] = task["kind"] == "result"
        task["frequency_word"] = t["frequencies"].get(task.get("frequency") or "", "")
        task["when"] = when_text(task, today, t, lang)
        task["when_short"] = when_text(task, today, t, lang, short=True)
        task["late"] = (task["due_date"] is not None and task["status"] in ("todo", "scheduled")
                        and task["due_date"][:10] < today)
        if task["due_date"]:
            task["day_number"] = int(task["due_date"][8:10])
            task["month_word"] = t["months"][int(task["due_date"][5:7]) - 1]
    return record["tasks"]


# The messages written by the app (urgent buttons, reminders of the agent, new date) are saved in French.
# Here: the French sentence -> the English sentence (the task name is translated with the task list).
AUTO_MESSAGES = [
    (r"^Bonjour (.*), n'oubliez pas : (.*) \((.*)\)\. Si c'est difficile, appelez le service \(onglet Numéros\)\.$",
     "Hello {0}, don't forget: {1} ({2}). If it is difficult, call the department (Numbers tab)."),
    (r"^Bonjour (.*), avez-vous fait : (.*) \? Pensez à envoyer le résultat avec le bouton « Ajouter le résultat »\.$",
     "Hello {0}, have you done: {1}? Remember to send the result with the button \"Add the result\"."),
    (r"^Bonjour (.*), votre médecin a fixé une nouvelle date pour : (.*)\. Nouvelle date : (.*)\.$",
     "Hello {0}, your doctor set a new date for: {1}. New date: {2}."),
]


def shown_message(text, lang, task_names=None):
    """A message written by the app is saved in French: show it in the patient's language."""
    for words in URGENT_REASONS.values():
        if text == words["fr"]:
            return words[lang]
    if lang == "en":
        for pattern, sentence in AUTO_MESSAGES:
            found = re.match(pattern, text)
            if found:
                parts = [(task_names or {}).get(x, x) for x in found.groups()]
                return sentence.format(*parts)
    return text


def initials(name):
    """"Dr Flavien Stocker" -> "FS" (for the round picture of the chat)"""
    words = [w for w in name.replace("Dr ", "").split() if w]
    return "".join(w[0] for w in words[:2]).upper() or "Dr"


def switch_language_url(endpoint, lang, **values):
    other = "en" if lang == "fr" else "fr"
    return url_for(endpoint, lang=other, **values), TEXTS[other]["lang_name"]


# =====================================================================
# Page 1: home (choose a patient - only for the demo)
# =====================================================================

# ---------- The demo patient: the app can be seen at once, without scanning anything ----------
DEMO_SCAN_ID = "000000000000de30"     # a fixed code for the fictional demo report


def demo_patient_id(con):
    """The patient_id of the demo patient (found by her stay: a patient can have several stays)."""
    row = con.execute("SELECT patient_id FROM stays WHERE source_file = ?", ("scan-" + DEMO_SCAN_ID,)).fetchone()
    return row["patient_id"] if row else None


def ensure_demo_patient():
    """If the database has no patient, add the FICTIONAL demo patient (Lucie EXEMPLE).
    Her reading was saved in samples/ (demo_record.json + demo_scan.json): no AI is needed to start.
    Her dates are moved to TODAY: she left the hospital 7 days ago, so the dates are always real
    (blood test in 3 days, consultation in about 3 weeks...). Her document is made again with these dates."""
    con = db.connect()
    if con.execute("SELECT 1 FROM stays WHERE source_file = ?", ("scan-" + DEMO_SCAN_ID,)).fetchone():   # already there
        con.close()
        return
    samples = os.path.join(db.FOLDER, "samples")
    with open(os.path.join(samples, "demo_record.json"), encoding="utf-8") as f:
        record = json.load(f)
    with open(os.path.join(samples, "demo_scan.json"), encoding="utf-8") as f:
        saved = json.load(f)

    # Move every date by the same number of days
    old_discharge = date.fromisoformat(record["stay"]["discharge_date"])
    discharge = date.today() - timedelta(days=7)
    shift = discharge - old_discharge
    record["stay"]["discharge_date"] = discharge.isoformat()
    for task in record["tasks"]:
        if task.get("due_date"):
            task["due_date"] = (date.fromisoformat(task["due_date"][:10]) + shift).isoformat()

    os.makedirs(scan.SCAN_FOLDER, exist_ok=True)
    image = os.path.join(scan.SCAN_FOLDER, DEMO_SCAN_ID + ".png")
    try:                                       # the document with the new dates
        import make_demo_pdf
        pdf = os.path.join(scan.SCAN_FOLDER, DEMO_SCAN_ID + ".pdf")
        make_demo_pdf.make(pdf, admission=discharge - timedelta(days=7), discharge=discharge)
        saved["lines"], saved["width"], saved["height"] = scan.read_pdf(pdf, image)
        os.remove(pdf)
    except Exception as error:                 # reportlab missing...: the saved page (with its old dates)
        print("[demo] document not made again:", error)
        with open(os.path.join(samples, "demo_page.png"), "rb") as f, open(image, "wb") as g:
            g.write(f.read())
    saved["photo"] = DEMO_SCAN_ID + ".png"
    with open(os.path.join(scan.SCAN_FOLDER, DEMO_SCAN_ID + ".json"), "w", encoding="utf-8") as f:
        json.dump(saved, f, ensure_ascii=False)
    patient_id, _ = db.save_record(con, record, "scan-" + DEMO_SCAN_ID)
    db.save_chat_message(con, patient_id, "doctor",
                         "Hello Mrs EXEMPLE, this is a reminder for your blood test at the laboratory. "
                         "Please send me the result here when you have it. Have a good day.",
                         (discharge + timedelta(days=5)).isoformat())
    con.close()


def intro_animation(lang):
    """The pieces for the welcome animation: the demo report photo, the lines to highlight
    (the follow-up sentences, found again on the photo) and the tasks they became."""
    path = os.path.join(scan.SCAN_FOLDER, DEMO_SCAN_ID + ".json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    with open(os.path.join(db.FOLDER, "samples", "demo_record.json"), encoding="utf-8") as f:
        record = json.load(f)
    marks = []
    for task in record["tasks"]:
        for i in scan.lines_of_sentence(task.get("source_sentence") or "", saved["lines"]):
            line = saved["lines"][i]
            marks.append({"x": line["x"] - 6, "y": line["y"] - 4, "w": line["w"] + 12, "h": line["h"] + 8})
    t = TEXTS[lang]
    con = db.connect()
    demo = demo_patient_id(con)
    if demo:
        record = db.get_patient_record(con, demo)
    con.close()
    cards = []
    for task in record["tasks"]:
        if task.get("due_date"):
            cards.append({"name": task_name(task, lang), "day": int(task["due_date"][8:10]),
                          "month": t["months"][int(task["due_date"][5:7]) - 1]})
    return {"photo_url": url_for("scan_file", scan_id=DEMO_SCAN_ID), "width": saved["width"],
            "height": saved["height"], "marks": marks, "cards": cards[:3]}

@app.route("/")
def home():
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    ensure_demo_patient()
    con = db.connect()
    patients = db.list_patients(con)
    con.close()

    for p in patients:
        p["discharged"] = t["discharged"].format(date=nice_date(p["discharge_date"], lang))
    switch_url, other_lang_name = switch_language_url("home", lang, today=today)
    con = db.connect()
    demo_id = demo_patient_id(con)
    con.close()
    demo = {"patient_id": demo_id} if demo_id else None
    return render_template("home.html", t=t, lang=lang, today=today, patients=patients, intro=intro_animation(lang), demo=demo,
                           switch_url=switch_url, other_lang_name=other_lang_name)


# =====================================================================
# Page 2: the patient page (one tab at a time)
# =====================================================================

def make_journey(discharge_date, tasks, today, t):
    """The "My journey" band: day number since the discharge, and a line from the discharge
    to the last dated task. Each task is a dot placed by its date (0 % = discharge, 100 % = end)."""
    if not discharge_date:
        return None
    start = date.fromisoformat(discharge_date[:10])
    now = date.fromisoformat(today)
    dated = [x for x in tasks if x["due_date"] and x["kind"] not in ("weight", "blood_pressure")]
    end = max([date.fromisoformat(x["due_date"][:10]) for x in dated] + [now + timedelta(days=7)])
    length = max((end - start).days, 1)

    def place(day):                       # position on the line, between 0 and 100
        return round(min(max((day - start).days / length, 0), 1) * 100, 1)

    dots = []
    for x in dated:
        dots.append({"left": place(date.fromisoformat(x["due_date"][:10])), "name": x["name"],
                     "done": x["status"] in ("done", "cancelled"), "late": x["late"]})
    # The next step: the first task still to do that has a date
    next_task = None
    for x in sorted(dated, key=lambda x: x["due_date"]):
        if x["status"] not in ("done", "cancelled"):
            next_task = x
            break
    days_left = (date.fromisoformat(next_task["due_date"][:10]) - now).days if next_task else None
    return {"day": (now - start).days, "start_word": start.strftime("%d/%m"), "end_word": end.strftime("%d/%m"),
            "today_left": place(now), "dots": dots, "next": next_task, "days_left": days_left}

@app.route("/patient/<patient_id>")
def patient_page(patient_id):
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    tab = request.args.get("tab", "todo")
    if tab not in TABS:
        tab = "todo"

    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    if record is None:                      # unknown patient (old link): back to the home page
        con.close()
        return redirect(url_for("home", lang=lang, today=today))
    chat = db.list_chat_messages(con, patient_id)
    weights = db.list_measures(con, patient_id, "weight")
    pressures = db.list_measures(con, patient_id, "blood_pressure")
    checks = db.list_daily_checks(con, patient_id, how_many=1)
    patient_documents = db.list_documents(con, patient_id)
    con.close()

    # ---------------- 1. TO DO ----------------
    tasks = tasks_with_words(record, today, t, lang)
    for task in tasks:
        task["documents_sent"] = len([d for d in patient_documents if d["task_id"] == task["task_id"]])
    # The measures (weight, blood pressure) are already in "Today": not repeated in the list
    tasks_to_do = [x for x in tasks if x["status"] not in ("done", "cancelled")
                   and x["kind"] not in ("weight", "blood_pressure")]
    tasks_finished = [x for x in tasks if x["status"] in ("done", "cancelled")]
    tasks_to_do.sort(key=lambda x: (x["due_date"] is None, x["due_date"] or ""))
    confirmation = None
    for task in tasks:
        if request.args.get("done") == str(task["task_id"]):
            confirmation = t["done_ok"].format(task=task["name"])

    # Daily measures: last value, done today?
    weight = {
        "last": number_text(weights[-1]["value"], lang) if weights else None,
        "today": bool(weights) and weights[-1]["day"] == today,
    }
    pressure = {
        "last": (number_text(pressures[-1]["value"], lang) + "/" + number_text(pressures[-1]["value2"], lang))
                if pressures else None,
        "today": bool(pressures) and pressures[-1]["day"] == today,
    }
    feeling_words = {"good": t["feeling_good"], "okay": t["feeling_okay"], "bad": t["feeling_bad"]}
    feeling_today = feeling_words.get(checks[0]["feeling"]) if checks and checks[0]["day"] == today else None
    # Weight and blood pressure only if they are asked (in the report, or by the doctor)
    measures_asked = followup.requested_measures(tasks, record["patient"], KB)

    # ---------------- 2. CALENDAR ----------------
    try:
        shown = date.fromisoformat(request.args.get("month", "") + "-01")
    except ValueError:
        shown = date.fromisoformat(today).replace(day=1)
    task_days = {x["due_date"][:10] for x in tasks if x["due_date"]}
    weeks = month_grid(shown.year, shown.month, task_days, today)
    month_tasks = [x for x in tasks if x["due_date"] and x["due_date"][:7] == shown.isoformat()[:7]]
    month_tasks.sort(key=lambda x: x["due_date"])
    previous_month = (shown - timedelta(days=1)).isoformat()[:7]
    next_month = (shown + timedelta(days=32)).replace(day=1).isoformat()[:7]

    # ---------------- 3. MESSAGES: a chat with the doctor of the report ----------------
    # The messages are grouped by day, like in a messaging app: [{"day": "09/06/2025", "messages": [...]}, ...]
    chat_days = []
    task_names = {x["description"]: task_name(x, "en") for x in record["tasks"]}
    for m in chat:
        m["shown_text"] = shown_message(m["text"], lang, task_names)
        day_word = nice_date(m["sent_at"], lang)
        if not chat_days or chat_days[-1]["day"] != day_word:
            chat_days.append({"day": day_word, "messages": []})
        chat_days[-1]["messages"].append(m)

    # ---------------- 4. MEDICINES ----------------
    order = ["new", "modified", "stopped", "discharge", "usual", "as_needed"]
    medicines = record["medications"]
    for med in medicines:
        med["category_word"] = t["categories"].get(med["category"], med["category"])
        med["important"] = med["category"] in ("new", "modified", "stopped")
        med["form"] = medicine_form(med["name"], med["dosage"])
        med["time_keys"] = times_of_day(med["dosage"])
        med["times"] = [t["times"][x] for x in med["time_keys"]]
        med["how"] = english.translate_dosage(med["dosage"]) if lang == "en" else med["dosage"]
        med["label"] = english.translate_medicine_name(med["name"]) if lang == "en" else med["name"]
        # A color only to find the medicine on the screen (same name = same color). NOT the real color.
        med["photo_key"] = box_photo_key(patient_id, med["name"])
        med["has_photo"] = os.path.exists(box_photo_path(med["photo_key"]))
        matches = official.medicine_page(med["name"])["data"]["matches"]
        med["official_url"] = matches[0]["url"] if matches else official.BDPM_SEARCH
    medicines.sort(key=lambda m: order.index(m["category"]) if m["category"] in order else 99)
    for number, med in enumerate(medicines):
        # A color only to find the medicine on the screen (each medicine has its own). NOT the real color.
        med["color"] = PILL_COLORS[number % len(PILL_COLORS)]

    # ---------------- 5. NUMBERS (and the doctors of the stay) ----------------
    stay = record["stay"] or {}
    doctor_name = stay.get("doctor_name") or t["doctor"]
    family_doctor = stay.get("family_doctor")
    scanned = (stay.get("source_file") or "").startswith("scan-")
    other_doctors = json.loads(stay.get("other_doctors") or "[]")
    department = stay.get("department") or ""
    department = english.translate_department(department) if lang == "en" else department.capitalize()
    numbers = []
    for c in CONTACTS["national"]:
        numbers.append({"number": c["number"], "tel": c["number"].replace(" ", ""), "urgent": c["urgent"],
                        "name": c[lang]["name"], "what": c[lang]["what"]})

    journey = make_journey(stay.get("discharge_date"), tasks, today, t)

    switch_url, other_lang_name = switch_language_url("patient_page", lang, patient_id=patient_id,
                                                      today=today, tab=tab)
    return render_template(
        "patient.html", journey=journey, t=t, lang=lang, today=today, tab=tab, patient=record["patient"],
        # to do
        tasks_to_do=tasks_to_do, tasks_finished=tasks_finished, confirmation=confirmation,
        count_todo=len(tasks_to_do),
        weight=weight, pressure=pressure, feelings=FEELINGS, feeling_words=feeling_words,
        show_weight="weight" in measures_asked, show_bp="blood_pressure" in measures_asked,
        feeling_today=feeling_today, saved=request.args.get("saved"),
        result_sent=request.args.get("sent"), file_refused=request.args.get("refused"),
        # calendar
        weeks=weeks, weekdays=t["weekdays"], month_title=t["months"][shown.month - 1] + " " + str(shown.year),
        month_tasks=month_tasks, previous_month=previous_month, next_month=next_month,
        # messages, medicines, numbers
        chat_days=chat_days, doctor_name=doctor_name, doctor_initials=initials(doctor_name),
        other_doctors=other_doctors, medicines=medicines, department=department,
        hospital_phone=stay.get("hospital_phone"), numbers=numbers,
        family_doctor=family_doctor, urgent_reasons=URGENT_REASONS, scanned=scanned,
        urgent_sent=request.args.get("urgent"), contact_saved=request.args.get("contact"),
        welcome=request.args.get("welcome"),
        switch_url=switch_url, other_lang_name=other_lang_name,
    )


# =====================================================================
# Actions (forms and buttons)
# =====================================================================
def back_to(patient_id, tab, **extra):
    return redirect(url_for("patient_page", patient_id=patient_id, lang=get_lang(), today=get_today(),
                            tab=tab, **extra))


@app.route("/patient/<patient_id>/task/<int:task_id>/done", methods=["POST"])
def task_done(patient_id, task_id):
    """Button "I did it"."""
    con = db.connect()
    if db.task_belongs_to_patient(con, task_id, patient_id):     # a patient can only change HIS OWN tasks
        db.update_task_status(con, task_id, "done")
    con.close()
    return back_to(patient_id, "todo", done=task_id)


@app.route("/patient/<patient_id>/measure", methods=["POST"])
def save_measure(patient_id):
    """Daily weight or blood pressure."""
    kind = request.form.get("kind")
    con = db.connect()
    if db.get_patient_record(con, patient_id) is not None:
        if kind == "weight":
            value = to_number(request.form.get("weight"))
            if value is not None:
                db.save_measure(con, patient_id, get_today(), "weight", value)
        elif kind == "blood_pressure":
            top = to_number(request.form.get("systolic"), whole=True)
            bottom = to_number(request.form.get("diastolic"), whole=True)
            if top is not None and bottom is not None:
                db.save_measure(con, patient_id, get_today(), "blood_pressure", top, bottom)
    con.close()
    return back_to(patient_id, "todo", saved=kind)


@app.route("/patient/<patient_id>/feeling", methods=["POST"])
def save_feeling(patient_id):
    """How are you today?"""
    feeling = request.form.get("feeling")
    con = db.connect()
    if feeling in FEELINGS and db.get_patient_record(con, patient_id) is not None:
        db.save_daily_check(con, patient_id, get_today(), feeling, None, None, None, "")
    con.close()
    return back_to(patient_id, "todo", saved="feeling")


@app.route("/patient/<patient_id>/urgent", methods=["POST"])
def urgent_message(patient_id):
    """The ONLY message the patient sends to the doctor: an urgent one, with a ready sentence.
    The doctor sees it in red on his page."""
    key = request.form.get("reason")
    con = db.connect()
    if key in URGENT_REASONS and db.get_patient_record(con, patient_id) is not None:
        db.save_chat_message(con, patient_id, "patient", URGENT_REASONS[key]["fr"], get_today())
    con.close()
    return back_to(patient_id, "messages", urgent=1)


@app.route("/patient/<patient_id>/contact", methods=["POST"])
def save_contact(patient_id):
    """The close person to warn in one tap (saved only in this app's database)."""
    name = request.form.get("contact_name", "").strip()[:60]
    phone = re.sub(r"[^\d+ ]", "", request.form.get("contact_phone", ""))[:20].strip()
    con = db.connect()
    if db.get_patient_record(con, patient_id) is not None:
        db.set_contact(con, patient_id, name, phone)
    con.close()
    return back_to(patient_id, "numbers", contact=1)


@app.route("/patient/<patient_id>/task/<int:task_id>/result", methods=["POST"])
def add_result(patient_id, task_id):
    """The patient sends a result file for a test (report, photo, MRI or X-ray images)."""
    uploaded = request.files.get("file")
    con = db.connect()
    if uploaded is None or not uploaded.filename or not db.task_belongs_to_patient(con, task_id, patient_id):
        con.close()
        return back_to(patient_id, "todo", refused=1)
    saved = documents.save_upload(uploaded)           # checks the type and the size, gives a random name
    if saved is None:
        con.close()
        return back_to(patient_id, "todo", refused=1)
    stored_name, kind, preview_name = saved

    # The app does NOT check what is inside the file: the doctor opens it and looks.
    db.save_document(con, task_id, patient_id, stored_name, uploaded.filename[:200], kind, preview_name, get_today())
    con.close()
    return back_to(patient_id, "todo", sent=task_id)


@app.errorhandler(RequestEntityTooLarge)
def file_too_big(error):
    """A file bigger than the limit: go back to the page with a message instead of an error.
    (Here we can't read the form, it is too big: the language and the day come from the address.)"""
    patient_id = request.view_args.get("patient_id") if request.view_args else None
    lang = request.args.get("lang", "en")
    today = request.args.get("today", date.today().isoformat())
    if patient_id:
        return redirect(url_for("patient_page", patient_id=patient_id, lang=lang, today=today, tab="todo", refused=1))
    return redirect(url_for("home", lang=lang, today=today))


@app.route("/files/<int:document_id>")
def show_file(document_id):
    """Show a result file (or the PNG preview of a DICOM with ?preview=1).
    DEMO ONLY: there is no login. A real app must check that the person is the patient or their doctor."""
    con = db.connect()
    document = db.get_document(con, document_id)
    con.close()
    if document is None:
        return "Document inconnu / Unknown document", 404
    if request.args.get("preview") and document["preview_name"]:
        return send_from_directory(documents.UPLOAD_FOLDER, document["preview_name"])
    as_download = document["kind"] == "dicom"            # a DICOM file is opened in a DICOM viewer
    return send_from_directory(documents.UPLOAD_FOLDER, document["stored_name"], as_attachment=as_download,
                               download_name=document["original_name"])


@app.route("/doctor/<patient_id>/document/<int:document_id>/read", methods=["POST"])
def document_read(patient_id, document_id):
    """The doctor pressed "Read" on a result."""
    con = db.connect()
    document = db.get_document(con, document_id)
    if document is not None and document["patient_id"] == patient_id:
        db.mark_document_read(con, document_id, get_today())
    con.close()
    return redirect(url_for("doctor_page", patient_id=patient_id, lang=get_lang(), today=get_today()))


@app.route("/patient/<patient_id>/calendar.ics")
def calendar_file(patient_id):
    """'Add to my calendar': an .ics file that Google, Apple and Outlook calendars can open.
    One event per task with a date, and a reminder the day before."""
    lang = get_lang()
    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    con.close()
    if record is None:
        return redirect(url_for("home", lang=lang))

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//post-discharge demo//EN"]
    for task in record["tasks"]:
        if not task["due_date"] or task["status"] in ("done", "cancelled"):
            continue
        day = date.fromisoformat(task["due_date"][:10])
        name = task_name(task, lang).replace(",", "\\,").replace(";", "\\;")
        lines += [
            "BEGIN:VEVENT",
            "UID:task-" + str(task["task_id"]) + "@post-discharge",
            "DTSTAMP:" + date.today().strftime("%Y%m%d") + "T000000Z",
            "DTSTART;VALUE=DATE:" + day.strftime("%Y%m%d"),               # a whole day
            "DTEND;VALUE=DATE:" + (day + timedelta(days=1)).strftime("%Y%m%d"),
            "SUMMARY:" + name,
            "BEGIN:VALARM", "TRIGGER:-P1D", "ACTION:DISPLAY", "DESCRIPTION:" + name, "END:VALARM",  # reminder the day before
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return Response("\r\n".join(lines) + "\r\n", mimetype="text/calendar",
                    headers={"Content-Disposition": "attachment; filename=my-care.ics"})


# =====================================================================
# Doctor actions: clarify a task, choose the measures, mark a task done
# =====================================================================
@app.route("/doctor/<patient_id>/task/<int:task_id>/clarify", methods=["POST"])
def clarify_task(patient_id, task_id):
    """The doctor says what to do and when (date, frequency, instruction for the patient)."""
    due = request.form.get("due_date", "")
    try:
        due = date.fromisoformat(due).isoformat()
    except ValueError:
        due = None                                    # no date: the doctor can leave it empty
    frequency = request.form.get("frequency")
    if frequency not in ("once", "daily", "weekly", "monthly"):
        frequency = "once"
    instructions = request.form.get("instructions", "").strip()[:300]
    con = db.connect()
    if db.task_belongs_to_patient(con, task_id, patient_id):
        db.clarify_task(con, task_id, due, frequency, instructions or None, get_today())
    con.close()
    return redirect(url_for("doctor_page", patient_id=patient_id, lang=get_lang(), today=get_today(), clarified=task_id))


@app.route("/doctor/<patient_id>/agent/<int:action_id>", methods=["POST"])
def decide_proposal(patient_id, action_id):
    """The doctor answers a proposal of the coordinator agent: approve (with a new date if asked) or ignore."""
    today = get_today()
    decision = request.form.get("decision")
    con = db.connect()
    if decision == "ignore":
        db.decide_agent_action(con, action_id, patient_id, "ignored", today)
    else:
        action = db.decide_agent_action(con, action_id, patient_id, "approved", today)
        new_date = request.form.get("new_date", "")
        if action and action["action"] == "suggest_new_date" and action["task_id"] and new_date:
            try:
                new_date = date.fromisoformat(new_date).isoformat()
            except ValueError:
                new_date = None
            if new_date:
                task = con.execute("SELECT * FROM tasks WHERE task_id = ?", (action["task_id"],)).fetchone()
                db.clarify_task(con, task["task_id"], new_date, task["frequency"] or "once", task["instructions"], today)
                # the patient is told, with a sentence written by people
                record = db.get_patient_record(con, patient_id)
                text = TEXTS["fr"]["new_date_msg"].format(first_name=record["patient"]["first_name"] or "",
                                                          task=task["description"], date=nice_date(new_date, "fr"))
                db.save_chat_message(con, patient_id, "assistant", text, today)
    con.close()
    return redirect(url_for("doctor_page", patient_id=patient_id, lang=get_lang(), today=today))


@app.route("/doctor/<patient_id>/measures", methods=["POST"])
def choose_measures(patient_id):
    """The doctor chooses which measures the patient types every day."""
    con = db.connect()
    if db.get_patient_record(con, patient_id) is not None:
        db.set_measures_asked(con, patient_id, request.form.get("ask_weight") == "1", request.form.get("ask_bp") == "1")
    con.close()
    return redirect(url_for("doctor_page", patient_id=patient_id, lang=get_lang(), today=get_today()))


@app.route("/doctor/<patient_id>/task/<int:task_id>/done", methods=["POST"])
def doctor_task_done(patient_id, task_id):
    """The doctor marks a task as done (for example a general follow-up he does himself)."""
    con = db.connect()
    if db.task_belongs_to_patient(con, task_id, patient_id):
        db.update_task_status(con, task_id, "done")
    con.close()
    return redirect(url_for("doctor_page", patient_id=patient_id, lang=get_lang(), today=get_today()))


# =====================================================================
# Page 3: the doctor page (demo) - to answer the patient's messages
# =====================================================================
@app.route("/doctor/<patient_id>", methods=["GET", "POST"])
def doctor_page(patient_id):
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    if record is None:
        con.close()
        return redirect(url_for("home", lang=lang, today=today))
    if request.method == "POST":
        text = request.form.get("text", "").strip()[:1000]
        if text:
            db.save_chat_message(con, patient_id, "doctor", text, today)
        con.close()
        return redirect(url_for("doctor_page", patient_id=patient_id, lang=lang, today=today))
    chat = db.list_chat_messages(con, patient_id)
    results = db.list_documents(con, patient_id)
    weights = db.list_measures(con, patient_id, "weight", how_many=14)
    pressures = db.list_measures(con, patient_id, "blood_pressure", how_many=14)
    feelings = db.list_daily_checks(con, patient_id, how_many=14)
    journal = db.list_agent_actions(con, patient_id)
    con.close()

    # ---- The coordinator agent: proposals waiting for the doctor + journal ----
    for a in journal:
        a["task_name"] = task_name(a, lang) if a["description"] else ""
        a["action_word"] = t["agent_actions"].get(a["action"], a["action"])
        a["date_word"] = nice_date(a["created_at"], lang)
        a["status_word"] = t["agent_status"].get(a["status"], a["status"])
        a["source_word"] = t["agent_source"].get(a["source"], a["source"])
    proposals = [a for a in journal if a["status"] == "proposed"]

    # ---- Results sent by the patient ----
    for d in results:
        d["task_name"] = task_name(d, lang)
        d["sent_word"] = nice_date(d["uploaded_at"], lang)
        d["read_word"] = nice_date(d["read_at"], lang) if d["read_at"] else None
    results_to_read = [d for d in results if not d["read_at"]]

    # ---- Everything requested in the report, with its state ----
    # state: late, todo, done, result_to_read, result_read  (+ the result files of each task)
    requested = tasks_with_words(record, today, t, lang)
    for task in requested:
        task["files"] = [d for d in results if d["task_id"] == task["task_id"]]
        if task["to_clarify"]:
            task["state"] = "to_clarify"
        elif any(not d["read_at"] for d in task["files"]):
            task["state"] = "result_to_read"
        elif task["files"]:
            task["state"] = "result_read"
        elif task["status"] in ("done", "cancelled"):
            task["state"] = "done"
        elif task["late"]:
            task["state"] = "late"
        else:
            task["state"] = "todo"
        task["state_word"] = t["doctor_states"][task["state"]]
        task["waits_result"] = task["kind"] == "result" and not task["files"]
        task["kind_word"] = t["kinds"][task["kind"]]
    requested.sort(key=lambda x: (x["due_date"] is None, x["due_date"] or ""))
    to_clarify = [x for x in requested if x["to_clarify"]]

    # ---- Measures and feelings typed by the patient (newest first) ----
    feeling_words = {"good": t["feeling_good"], "okay": t["feeling_okay"], "bad": t["feeling_bad"]}
    days = {}
    for m in weights:
        days.setdefault(m["day"], {})["weight"] = number_text(m["value"], lang) + " kg"
    for m in pressures:
        days.setdefault(m["day"], {})["pressure"] = number_text(m["value"], lang) + "/" + number_text(m["value2"], lang)
    for c in feelings:
        if c["feeling"]:
            days.setdefault(c["day"], {})["feeling"] = feeling_words.get(c["feeling"], "")
    measures = []
    for day in sorted(days, reverse=True)[:7]:
        row = days[day]
        row["date"] = nice_date(day, lang)
        measures.append(row)

    # ---- Chat ----
    for m in chat:
        m["date_word"] = nice_date(m["sent_at"], lang)

    stay = record["stay"] or {}
    switch_url, other_lang_name = switch_language_url("doctor_page", lang, patient_id=patient_id, today=today)
    # The patient's urgent messages (the only messages he can send): shown in red at the top
    urgent_messages = [m for m in chat if m["sender"] == "patient" and (m["text"] or "").startswith("🔴")]
    return render_template("doctor.html", urgent_messages=urgent_messages, t=t, lang=lang, today=today, patient=record["patient"],
                           discharge_word=nice_date(stay.get("discharge_date"), lang),
                           department=(english.translate_department(stay.get("department") or "") if lang == "en"
                                       else (stay.get("department") or "").capitalize()),
                           requested=requested, results_to_read=results_to_read, measures=measures, chat=chat,
                           to_clarify=to_clarify, frequencies=t["frequencies"],
                           ask_weight=bool(record["patient"].get("ask_weight")), ask_bp=bool(record["patient"].get("ask_bp")),
                           measures_from_report=followup.requested_measures(requested, {}, KB),   # asked in the report itself
                           clarified=request.args.get("clarified"),
                           proposals=proposals, journal=journal[:12],
                           switch_url=switch_url, other_lang_name=other_lang_name)

# =====================================================================
# Page 4: "Scan my report" - the camera finds the sheet, the app reads it, the tasks appear
# =====================================================================
# The scans being read (in memory, for the demo). The photos are in scans/ (never on GitHub).
SCANS = {}
PHOTO_TYPES = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}


def analyze_in_background(scan_id, text):
    """The AI can take 1 to 3 minutes on a laptop: it works in the background,
    and the page asks every 2 seconds "is it finished?" (/scan/<id>/status)."""
    job = SCANS[scan_id]

    class NoAI:                                        # if Ollama does not answer: rules only, no tasks
        def extract_tasks(self, report_text):
            return [], []

    try:
        from llm_extractor import LocalExtractor
        job["record"] = extraction.analyze(text, LocalExtractor())
    except SystemExit as error:                        # llm_extractor stops with SystemExit if Ollama is off
        job["record"] = extraction.analyze(text, NoAI())
        job["warning"] = "no_ai"
        print("[scan] the AI did not answer:", error)
    except Exception as error:                         # we never show a broken page: we explain
        job["state"], job["error"] = "error", str(error)
        print("[scan] error:", error)
        return
    # save the reading next to the photo, to show "where it is written" later
    with open(os.path.join(scan.SCAN_FOLDER, scan_id + ".json"), "w", encoding="utf-8") as f:
        json.dump({"lines": job["lines"], "width": job["width"], "height": job["height"], "photo": job["photo"],
                   "source": job.get("source", "photo")},
                  f, ensure_ascii=False)
    job["state"] = "done"


@app.route("/scan")
def scan_page():
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    switch_url, other_lang_name = switch_language_url("scan_page", lang, today=today)
    return render_template("scan.html", t=t, s=t["scan"], lang=lang, today=today,
                           switch_url=switch_url, other_lang_name=other_lang_name)


@app.route("/scan/photo", methods=["POST"])
def scan_photo():
    """Receive the photo (already straightened by the browser), read it with OCR, find the parts.
    Return the frames to draw at once; the AI works in the background."""
    from PIL import Image, UnidentifiedImageError
    os.makedirs(scan.SCAN_FOLDER, exist_ok=True)
    scan_id = scan.new_scan_id()
    if request.form.get("demo") == "1":                          # the fictional demo report
        source = os.path.join(db.FOLDER, "samples", "compte_rendu_FICTIF.png")
        file_name = scan_id + ".png"
        with open(source, "rb") as f, open(os.path.join(scan.SCAN_FOLDER, file_name), "wb") as g:
            g.write(f.read())
    elif request.form.get("demo") == "pdf" or request.files.get("document"):
        # A PDF (downloaded from Mon espace santé): the text is read directly from the file
        pdf_path = os.path.join(scan.SCAN_FOLDER, scan_id + ".pdf")
        if request.form.get("demo") == "pdf":
            with open(os.path.join(db.FOLDER, "samples", "compte_rendu_FICTIF.pdf"), "rb") as f, open(pdf_path, "wb") as g:
                g.write(f.read())
        else:
            request.files["document"].save(pdf_path)
        with open(pdf_path, "rb") as f:
            if f.read(5) != b"%PDF-":                            # not a real PDF: refused
                os.remove(pdf_path)
                return jsonify({"error": "not_a_pdf"}), 400
        file_name = scan_id + ".png"
        try:
            lines, width, height = scan.read_pdf(pdf_path, os.path.join(scan.SCAN_FOLDER, file_name))
        except ImportError as error:                             # pdfplumber / pypdfium2 not installed
            print("[import] PDF error:", error, "-> pip install pdfplumber pypdfium2")
            return jsonify({"error": "pdf_libs"}), 500
        except Exception as error:                               # a broken PDF, a password...
            print("[import] PDF error:", error)
            return jsonify({"error": "not_a_pdf"}), 400
        finally:
            if os.path.exists(pdf_path):
                os.remove(pdf_path)                              # we keep only the image and the text
        return start_reading(scan_id, file_name, lines, width, height, "pdf")
    else:
        photo = request.files.get("photo")
        if photo is None:
            return jsonify({"error": "no_photo"}), 400
        try:
            image = Image.open(photo.stream)
            kind = PHOTO_TYPES.get(image.format)
            if kind is None:
                return jsonify({"error": "not_a_photo"}), 400
            file_name = scan_id + "." + kind
            image.save(os.path.join(scan.SCAN_FOLDER, file_name))   # saved again by PIL: only the picture
        except (UnidentifiedImageError, OSError):
            return jsonify({"error": "not_a_photo"}), 400

    try:
        lines, width, height = scan.read_photo(os.path.join(scan.SCAN_FOLDER, file_name))
    except Exception as error:                                   # Tesseract not installed, for example
        print("[scan] OCR error:", error)
        return jsonify({"error": "ocr", "detail": str(error)}), 500
    return start_reading(scan_id, file_name, lines, width, height, "photo")


def start_reading(scan_id, file_name, lines, width, height, source):
    """Same for a PDF and a photo: find the parts, then the AI reads the text in the background."""
    if len(lines) < 3:
        return jsonify({"error": "no_text"}), 422
    zones = scan.find_zones(lines)
    SCANS[scan_id] = {"state": "thinking", "photo": file_name, "lines": lines, "width": width, "height": height,
                      "source": source, "started": time.time()}
    threading.Thread(target=analyze_in_background, args=(scan_id, scan.text_of(lines)), daemon=True).start()
    return jsonify({"scan_id": scan_id, "width": width, "height": height, "zones": zones,
                    "lines": [{k: l[k] for k in ("x", "y", "w", "h")} for l in lines],
                    "photo_url": url_for("scan_file", scan_id=scan_id)})


@app.route("/scan/<scan_id>/photo")
def scan_file(scan_id):
    if not re.fullmatch(r"[0-9a-f]{16}", scan_id):
        abort(404)
    for kind in PHOTO_TYPES.values():
        if os.path.exists(os.path.join(scan.SCAN_FOLDER, scan_id + "." + kind)):
            return send_from_directory(scan.SCAN_FOLDER, scan_id + "." + kind)
    abort(404)


def preview_tasks(record, lines, today, t, lang):
    """The tasks found, with the words of the app, BEFORE saving them (the same look as the To do list)."""
    tasks = []
    for i, task in enumerate(record["tasks"]):
        item = {**task, "index": i, "status": "todo", "frequency": None, "confirmed_at": None}
        item["name"] = task_name(item, lang)
        shown_type = "appointment" if followup.is_appointment(item) else item["type"]
        item["type_word"] = t["types"].get(shown_type, shown_type)
        item["when"] = when_text(item, today, t, lang)
        item["late"] = bool(item["due_date"]) and item["due_date"][:10] < today
        if item["due_date"]:
            item["day_number"] = int(item["due_date"][8:10])
            item["month_word"] = t["months"][int(item["due_date"][5:7]) - 1][:4]
        item["lines"] = scan.lines_of_sentence(task["source_sentence"], lines)
        item["place_kind"] = official.place_kind_for_task(item)
        tasks.append(item)
    tasks.sort(key=lambda x: (x["due_date"] is None, x["due_date"] or ""))
    return tasks


@app.route("/scan/<scan_id>/status")
def scan_status(scan_id):
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    job = SCANS.get(scan_id)
    if job is None:
        return jsonify({"state": "unknown"}), 404
    answer = {"state": job["state"], "seconds": round(time.time() - job["started"])}
    if job["state"] == "error":
        answer["error"] = job.get("error", "")
    if job["state"] == "done":
        record = job["record"]
        stay, patient = record["stay"], record["patient"]
        answer.update({
            "warning": job.get("warning"),
            "patient": " ".join(x for x in [patient.get("first_name"), patient.get("last_name")] if x),
            "department": english.translate_department(stay.get("department") or "") if lang == "en"
                          else (stay.get("department") or ""),
            "discharge_date": stay.get("discharge_date"),
            "discharge_word": nice_date(stay.get("discharge_date"), lang),
            "doctor": stay.get("doctor_name"), "family_doctor": stay.get("family_doctor"),
            "hospital_phone": stay.get("hospital_phone"),
            "tasks": preview_tasks(record, job["lines"], today, t, lang),
            "medicines": [{"name": english.translate_medicine_name(m["name"]) if lang == "en" else m["name"],
                           "how": english.translate_dosage(m["dosage"]) if lang == "en" else m["dosage"],
                           "category": m["category"], "category_word": t["categories"].get(m["category"], ""),
                           "important": m["category"] in ("new", "modified", "stopped")}
                          for m in record["medications"]],
            "rejected": len(record.get("rejected", [])),
        })
    return jsonify(answer)


@app.route("/scan/<scan_id>/save", methods=["POST"])
def scan_save(scan_id):
    """Create the follow-up with the tasks the patient kept. If the discharge date was not read on the
    photo, the patient gives it, and the CODE computes the dates again (never the AI)."""
    lang, today = get_lang(), get_today()
    job = SCANS.get(scan_id)
    if job is None or job["state"] != "done":
        return redirect(url_for("scan_page", lang=lang, today=today))
    record = job["record"]
    kept = {int(i) for i in request.form.getlist("keep") if i.isdigit()}
    try:
        typed_date = date.fromisoformat(request.form.get("discharge_date", "")).isoformat()
    except ValueError:
        typed_date = None
    if typed_date and typed_date != record["stay"].get("discharge_date"):
        record["stay"]["discharge_date"] = typed_date
        for task in record["tasks"]:
            task["due_date"], task["due_text"] = extraction.choose_due_date(task["due_text"], task["source_sentence"],
                                                                            typed_date)
    to_save = {**record, "tasks": [task for i, task in enumerate(record["tasks"]) if i in kept]}
    if not to_save["patient"].get("last_name"):
        to_save["patient"] = {**to_save["patient"], "last_name": "Patient", "first_name": to_save["patient"].get("first_name") or ""}
    con = db.connect()
    patient_id, _ = db.save_record(con, to_save, "scan-" + scan_id)
    con.close()
    SCANS.pop(scan_id, None)
    return redirect(url_for("patient_page", patient_id=patient_id, lang=lang, today=today, tab="todo", welcome=1))


@app.route("/patient/<patient_id>/document")
def scanned_document(patient_id):
    """"Where is it written?": the photo of the scanned report, with the sentence of a task highlighted."""
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    con.close()
    stay = (record or {}).get("stay") or {}
    source = stay.get("source_file") or ""
    if record is None or not source.startswith("scan-"):
        return redirect(url_for("patient_page", patient_id=patient_id, lang=lang, today=today))
    scan_id = source[len("scan-"):]
    path = os.path.join(scan.SCAN_FOLDER, scan_id + ".json")
    if not re.fullmatch(r"[0-9a-f]{16}", scan_id) or not os.path.exists(path):
        return redirect(url_for("patient_page", patient_id=patient_id, lang=lang, today=today))
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    task = next((x for x in record["tasks"] if str(x["task_id"]) == request.args.get("task", "")), None)
    boxes = [saved["lines"][i] for i in scan.lines_of_sentence(task["source_sentence"], saved["lines"])] if task else []
    switch_url, other_lang_name = switch_language_url("scanned_document", lang, patient_id=patient_id, today=today,
                                                      task=request.args.get("task", ""))
    return render_template("document.html", t=t, s=t["scan"], lang=lang, today=today, patient=record["patient"],
                           task_name=task_name(task, lang) if task else "", boxes=boxes,
                           width=saved["width"], height=saved["height"],
                           photo_url=url_for("scan_file", scan_id=scan_id),
                           switch_url=switch_url, other_lang_name=other_lang_name)



# =====================================================================
# Page 6: BEHIND THE SCENES - how the app read this report, step by step, with the real proofs
# =====================================================================
def load_scan(stay):
    """The saved reading of a scanned report (photo size and OCR lines), or None."""
    source = (stay or {}).get("source_file") or ""
    scan_id = source[len("scan-"):] if source.startswith("scan-") else ""
    path = os.path.join(scan.SCAN_FOLDER, scan_id + ".json")
    if not re.fullmatch(r"[0-9a-f]{16}", scan_id) or not os.path.exists(path):
        return None, None
    with open(path, encoding="utf-8") as f:
        return scan_id, json.load(f)


def written_area(saved):
    """The part of the page where something is written (+ a margin): the document is shown bigger."""
    if not saved or not saved.get("lines"):
        return None
    lines = sorted(saved["lines"], key=lambda l: l["y"])
    # a small line far below the text (a footer like "Page 1/1") is not kept: it would make the page tiny
    while len(lines) > 3 and lines[-1]["y"] - (lines[-2]["y"] + lines[-2]["h"]) > 0.15 * saved["height"]:
        lines = lines[:-1]
    x1 = max(min(l["x"] for l in lines) - 60, 0)
    y1 = max(min(l["y"] for l in lines) - 40, 0)
    x2 = min(max(l["x"] + l["w"] for l in lines) + 40, saved["width"])
    y2 = min(max(l["y"] + l["h"] for l in lines) + 40, saved["height"])
    return {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1}


@app.route("/patient/<patient_id>/how")
def how_page(patient_id):
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    con.close()
    if record is None:
        return redirect(url_for("home", lang=lang, today=today))
    stay = record["stay"] or {}
    scan_id, saved = load_scan(stay)

    proofs = []
    for task in record["tasks"]:
        sentence = task["source_sentence"] or ""
        proof = {"name": task_name(task, lang), "type_word": t["types"].get(task["type"], task["type"]),
                 "sentence": sentence, "due_text": task["due_text"] or "",
                 "due_word": nice_date(task["due_date"], lang) if task["due_date"] else None,
                 "crop": None, "score": None, "boxes": []}
        # The words of the sentence that we find again in the document (the "proof" check)
        if saved:
            found = scan.lines_of_sentence(sentence, saved["lines"])
            if found:
                boxes = [saved["lines"][i] for i in found]
                x1 = min(b["x"] for b in boxes) - 14
                y1 = min(b["y"] for b in boxes) - 10
                x2 = max(b["x"] + b["w"] for b in boxes) + 14
                y2 = max(b["y"] + b["h"] for b in boxes) + 10
                proof["crop"] = {"x": max(x1, 0), "y": max(y1, 0), "w": x2 - x1, "h": y2 - y1}
                proof["boxes"] = [{k: b[k] for k in ("x", "y", "w", "h")} for b in boxes]
                line_words = llm_extractor.words_of(" ".join(b["text"] for b in boxes))
                sentence_words = llm_extractor.words_of(sentence)
                if sentence_words:
                    proof["score"] = round(100 * len(sentence_words & line_words) / len(sentence_words))
        # The sentence with the time words highlighted (escaped first: the report text is never trusted as HTML)
        safe_sentence = str(escape(sentence))
        if proof["due_text"] and proof["due_text"] in sentence:
            marked = str(escape(proof["due_text"]))
            safe_sentence = safe_sentence.replace(marked, "<mark>" + marked + "</mark>", 1)
        proof["sentence_html"] = Markup(safe_sentence)
        proofs.append(proof)

    # The medicines: the line(s) of the document where their name is written
    medicines = record["medications"]
    meds = []
    for med in medicines:
        boxes = []
        if saved:
            name = med["name"].lower()
            boxes = [{k: line[k] for k in ("x", "y", "w", "h")} for line in saved["lines"]
                     if name and name in line["text"].lower()][:2]
        meds.append({"name": english.translate_medicine_name(med["name"]) if lang == "en" else med["name"],
                     "dosage": english.translate_dosage(med["dosage"]) if lang == "en" else med["dosage"],
                     "boxes": boxes})
    switch_url, other_lang_name = switch_language_url("how_page", lang, patient_id=patient_id, today=today)
    return render_template(
        "how.html", t=t, h=t["how"], lang=lang, today=today, patient=record["patient"],
        proofs=proofs, meds=meds, view=written_area(saved), scanned=bool(saved), saved=saved,
        photo_url=url_for("scan_file", scan_id=scan_id) if saved else None,
        line_count=len(saved["lines"]) if saved else None,
        source_file=stay.get("source_file") or "",
        discharge_word=nice_date(stay.get("discharge_date"), lang),
        n_meds=len(medicines), n_new=len([m for m in medicines if m["category"] in ("new", "modified", "stopped")]),
        hospital_phone=stay.get("hospital_phone"), doctor_name=stay.get("doctor_name"),
        family_doctor=stay.get("family_doctor"),
        n_rules=len(KB.get("expected_followups", [])),
        switch_url=switch_url, other_lang_name=other_lang_name)


# =====================================================================
# Photo of MY medicine box: the patient takes a photo of his own box. It is the only image that is
# sure to be HIS medicine (a photo from the internet could be another dose, another brand).
# =====================================================================
BOX_FOLDER = os.path.join(documents.UPLOAD_FOLDER, "boxes")


def box_photo_key(patient_id, medicine_name):
    import hashlib
    return hashlib.sha1((patient_id + "|" + medicine_name.lower()).encode("utf-8")).hexdigest()[:20]


def box_photo_path(key):
    return os.path.join(BOX_FOLDER, key + ".jpg")


@app.route("/patient/<patient_id>/medicine/photo", methods=["POST"])
def medicine_photo(patient_id):
    from PIL import Image, ImageOps, UnidentifiedImageError
    lang, today = get_lang(), get_today()
    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    con.close()
    names = [m["name"] for m in (record or {}).get("medications", [])]
    name, photo = request.form.get("name", ""), request.files.get("photo")
    if record is None or name not in names or photo is None:
        return back_to(patient_id, "medicines")
    try:
        image = ImageOps.exif_transpose(Image.open(photo.stream)).convert("RGB")   # turn it the right way up
        image.thumbnail((900, 900))
        os.makedirs(BOX_FOLDER, exist_ok=True)
        image.save(box_photo_path(box_photo_key(patient_id, name)), "JPEG", quality=85)  # saved again: only the picture
    except (UnidentifiedImageError, OSError):
        return redirect(url_for("patient_page", patient_id=patient_id, lang=lang, today=today, tab="medicines", refused=1))
    return redirect(url_for("patient_page", patient_id=patient_id, lang=lang, today=today, tab="medicines"))


@app.route("/patient/<patient_id>/medicine/photo/<key>")
def medicine_photo_file(patient_id, key):
    if not re.fullmatch(r"[0-9a-f]{20}", key) or not os.path.exists(box_photo_path(key)):
        abort(404)
    return send_from_directory(BOX_FOLDER, key + ".jpg")


# =====================================================================
# Page 7: THE AGENT'S ROUND (care team). The agent runs in an agent HARNESS:
#   Pi (.pi/mcp.json, harness/pi_coordinateur.md) if installed: small and fast,
#   or OpenCode (opencode.json: agents coordinateur, verificateur, sources).
# Both give the model ONLY our MCP tools (suivi, sources); the code checks every action.
# We start "opencode run" in the background and show each step LIVE (its JSON events).
# If OpenCode is not installed, the same round is done by the backup rules (agent.py), so the demo works.
# =====================================================================
import shutil
import subprocess

ROUND = {"state": "idle", "steps": [], "summary": "", "engine": "", "started": None, "error": None}
ROUND_FILE = os.path.join(official.DATA_FOLDER, "last_round.json")


def round_step(kind, tool="", data=None, output=None, ok=None):
    ROUND["steps"].append({"kind": kind, "tool": tool, "data": data or {}, "output": output, "ok": ok,
                           "at": round(time.time() - ROUND["started"], 1)})


def read_tool_output(text):
    """The answer of a tool, as data if it is JSON."""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


def run_round_opencode(today):
    exe = shutil.which("opencode")
    command = [exe, "run", "--agent", "coordinateur", "--format", "json", f"Do the daily round of {today}."]
    env = {**os.environ, "SUIVI_TODAY": today, "SUIVI_SOURCE": "agent"}
    process = subprocess.Popen(command, cwd=db.FOLDER, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding="utf-8", errors="replace")
    stop = threading.Timer(600, process.kill)              # 10 minutes at most
    stop.start()
    for line in process.stdout:
        line = line.strip()
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        part = event.get("part", {})
        if event.get("type") == "tool_use":
            state = part.get("state", {})
            tool, output = part.get("tool", ""), state.get("output")
            if tool == "task":                                  # a subagent (the checker) answered
                answer = re.sub(r"<[^>]+>", "", output or "").strip()
                round_step("check", tool, state.get("input"), answer, answer.upper().startswith("OK"))
            else:
                result = read_tool_output(output)
                ok = result.get("accepted") if isinstance(result, dict) and "accepted" in result else None
                round_step("tool", tool, state.get("input"), result, ok)
        elif event.get("type") == "text" and part.get("text", "").strip():
            ROUND["summary"] = part["text"].strip()
    process.wait()
    stop.cancel()


def run_round_pi(today):
    """The round in the Pi harness (lighter and faster than OpenCode on a computer without graphics card)."""
    with open(os.path.join(db.FOLDER, "harness", "pi_coordinateur.md"), encoding="utf-8") as f:
        system_prompt = f.read()
    command = [shutil.which("pi"), "-a", "-p", "--mode", "json", "--no-builtin-tools",
               "--provider", "ollama", "--model", os.environ.get("MODEL", "qwen2.5:7b"),
               "--system-prompt", system_prompt, f"Do the daily round of {today}."]
    env = {**os.environ, "SUIVI_TODAY": today, "SUIVI_SOURCE": "agent"}
    process = subprocess.Popen(command, cwd=db.FOLDER, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    stop = threading.Timer(600, process.kill)              # 10 minutes at most
    stop.start()
    calls = {}
    for line in process.stdout:
        line = line.strip()
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event.get("type") == "tool_execution_start":
            calls[event.get("toolCallId")] = event.get("args") or {}
        elif event.get("type") == "tool_execution_end":
            tool = (event.get("toolName") or "").replace("mcp__", "").replace("__", "_")   # mcp__suivi__faits -> suivi_faits
            content = (event.get("result") or {}).get("content") or []
            result = read_tool_output("".join(part.get("text", "") for part in content))
            ok = result.get("accepted") if isinstance(result, dict) and "accepted" in result else None
            round_step("tool", tool, calls.get(event.get("toolCallId"), {}), result, ok)
        elif event.get("type") == "message_end":
            message = event.get("message") or {}
            text = "".join(part.get("text", "") for part in message.get("content") or [] if part.get("type") == "text")
            if message.get("role") == "assistant" and text.strip():
                ROUND["summary"] = text.strip()
    process.wait()
    stop.cancel()


def run_round_rules(today):
    """Same round without OpenCode: the backup rules of agent.py, through the SAME checks."""
    import agent
    from checks import load_knowledge_base
    kb = load_knowledge_base()
    con = db.connect()
    lines = []
    for p in db.list_patients(con):
        round_step("tool", "suivi_faits", {"patient_id": p["patient_id"]}, {"patient": p["first_name"]})
        facts = agent.gather_facts(con, p["patient_id"], today, kb)
        for action in agent.rule_actions(facts, kb):
            result = agent.do_action(con, p["patient_id"], action, facts, today, kb, "rules")
            round_step("tool", "suivi_proposer", {"patient_id": p["patient_id"], **action}, result, result["accepted"])
            if result["accepted"]:
                label = TEXTS["en"]["agent_round"]["actions"].get(action["action"], action["action"])
                lines.append(f"{p['first_name']}: {label} ({result.get('task_en') or result['task'] or '-'})")
    con.close()
    ROUND["summary"] = "\n".join(lines) or "Rien à signaler aujourd'hui."


def ollama_is_running():
    """OpenCode needs the local model: is Ollama answering? (if not, we use the backup rules)"""
    import urllib.request
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=3):
            return True
    except OSError:
        return False


def run_round(today):
    try:
        if shutil.which("pi") and ollama_is_running():          # 1. Pi (faster)
            ROUND["engine"] = "Pi"
            run_round_pi(today)
        elif shutil.which("opencode") and ollama_is_running():  # 2. OpenCode
            ROUND["engine"] = "OpenCode"
            run_round_opencode(today)
        else:
            ROUND["engine"] = "rules"
            run_round_rules(today)
        ROUND["state"] = "done"
    except Exception as error:
        ROUND.update(state="error", error=str(error))
    ROUND["day"] = today
    with open(ROUND_FILE, "w", encoding="utf-8") as f:
        json.dump(ROUND, f, ensure_ascii=False)


# ---------- The AUTOMATIC round: every morning, without opening anything ----------
# While the app runs, it starts the round by itself once a day, after AUTO_ROUND_HOUR (8 h by default).
# The result is on the page "Today's round" (and in data/last_round.json). Turn it off: AUTO_ROUND=0
AUTO_ROUND_HOUR = int(os.environ.get("AUTO_ROUND_HOUR", "8"))


def automatic_rounds():
    from datetime import datetime
    while True:
        now = datetime.now()
        today = now.date().isoformat()
        done_today = False
        if os.path.exists(ROUND_FILE):
            with open(ROUND_FILE, encoding="utf-8") as f:
                done_today = json.load(f).get("day") == today
        if now.hour >= AUTO_ROUND_HOUR and not done_today and ROUND["state"] != "running":
            print(f"[agent] automatic round of {today}")
            ROUND.update(state="running", steps=[], summary="", engine="", started=time.time(), error=None)
            run_round(today)
        time.sleep(600)                                      # look again in 10 minutes


def start_automatic_rounds():
    if os.environ.get("AUTO_ROUND", "1") != "0":
        threading.Thread(target=automatic_rounds, daemon=True).start()


@app.route("/agent")
def agent_page():
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    if ROUND["state"] == "idle" and os.path.exists(ROUND_FILE):        # show the last round
        with open(ROUND_FILE, encoding="utf-8") as f:
            ROUND.update(json.load(f))
    con = db.connect()
    names = {p["patient_id"]: f"{p['first_name']} {p['last_name']}" for p in db.list_patients(con)}
    con.close()
    switch_url, other_lang_name = switch_language_url("agent_page", lang, today=today)
    return render_template("agent.html", t=t, a=t["agent_round"], lang=lang, today=today, names=names,
                           has_opencode=bool(shutil.which("opencode")),
                           switch_url=switch_url, other_lang_name=other_lang_name)


@app.route("/agent/run", methods=["POST"])
def agent_run():
    today = get_today()
    if ROUND["state"] != "running":
        ROUND.update(state="running", steps=[], summary="", engine="", started=time.time(), error=None)
        threading.Thread(target=run_round, args=(today,), daemon=True).start()
    return jsonify({"state": ROUND["state"]})


@app.route("/agent/trace")
def agent_trace():
    return jsonify({k: ROUND[k] for k in ("state", "steps", "summary", "engine", "error")})

# =====================================================================
# Page 5: the MAP - where to do a test (labs, imaging centers), from OFFICIAL data (FINESS)
# =====================================================================
@app.route("/patient/<patient_id>/map")
def map_page(patient_id):
    """Only if the patient WANTS it: he chooses what he looks for (lab, imaging, pharmacy, hospital),
    then gives his position. Nothing is proposed by itself."""
    lang, today = get_lang(), get_today()
    t = TEXTS[lang]
    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    con.close()
    if record is None:
        return redirect(url_for("home", lang=lang, today=today))
    kind = request.args.get("kind")
    if kind not in MAP_KINDS:
        kind = None

    # Where is the patient? 1) the browser position  2) a postal code (API Adresse). Never saved.
    position, position_error = None, None
    demo = bool(request.args.get("demo"))
    try:
        position = {"lat": float(request.args["lat"]), "lon": float(request.args["lon"]), "label": t["map"]["my_position"]}
    except (KeyError, ValueError):
        where = request.args.get("where", "").strip()[:80]
        if where:
            try:
                position = official.geocode(where)["data"] or None
                position_error = None if position else "not_found"
            except official.SourceError:
                position_error = "offline"
    if position is None and demo:
        center = json.load(open(os.path.join(official.DATA_FOLDER, "places_demo.json"), encoding="utf-8"))["demo_center"]
        position = {**center, "label": t["map"]["demo_position"]}

    # The REAL places (official FINESS file). If they are not downloaded yet: need_download = True
    places = official.places_near(position["lat"], position["lon"], kind, limit=8, demo=demo) \
        if (position and kind) else None
    need_download = bool(position and kind and places is None)
    if places:
        for p in places["data"]:
            p["tel"] = re.sub(r"[^\d+]", "", p.get("phone") or "")
            p["directions"] = ("https://www.openstreetmap.org/directions?engine=fossgis_osrm_foot&route="
                               f"{position['lat']}%2C{position['lon']}%3B{p['lat']}%2C{p['lon']}")
            p["kind_word"] = t["map"]["kinds"].get(p["kind"], "")
    switch_url, other_lang_name = switch_language_url("map_page", lang, patient_id=patient_id, today=today,
                                                      kind=kind or "")
    return render_template("map.html", t=t, m=t["map"], lang=lang, today=today, patient=record["patient"],
                           kind=kind, kinds=MAP_KINDS, position=position, position_error=position_error,
                           places=places, need_download=need_download, finess_status=finess.STATUS,
                           switch_url=switch_url, other_lang_name=other_lang_name)



@app.route("/patient/<patient_id>/places")
def places_json(patient_id):
    """The map INSIDE the app (tab Numbers) asks here, without changing page:
    ?kind=pharmacy & (lat=..&lon=..  or  where=75015). Answer in JSON. The position is never saved."""
    lang = get_lang()
    t = TEXTS[lang]
    kind = request.args.get("kind")
    if kind not in MAP_KINDS:
        return jsonify({"error": "kind"}), 400
    try:
        position = {"lat": float(request.args["lat"]), "lon": float(request.args["lon"])}
    except (KeyError, ValueError):
        where = request.args.get("where", "").strip()[:80]
        if not where:
            return jsonify({"error": "need_position"}), 400
        try:
            position = official.geocode(where)["data"] or None
        except official.SourceError:
            return jsonify({"error": "offline"})
        if not position:
            return jsonify({"error": "not_found"})
    places = official.places_near(position["lat"], position["lon"], kind, limit=8)
    if places is None:
        return jsonify({"need_download": True, "position": position})
    result = []
    for p in places["data"]:
        result.append({"name": p["name"], "address": p.get("address", ""), "km": p["distance_km"],
                       "lat": p["lat"], "lon": p["lon"], "tel": re.sub(r"[^\d+]", "", p.get("phone") or ""),
                       "phone": p.get("phone") or "",
                       "directions": ("https://www.openstreetmap.org/directions?engine=fossgis_osrm_foot&route="
                                      f"{position['lat']}%2C{position['lon']}%3B{p['lat']}%2C{p['lon']}")})
    return jsonify({"position": position, "places": result,
                    "source": t["map"]["source"].format(source=places.get("source") or "—",
                                                        date=places.get("data_date") or places.get("retrieved_on"))})


@app.route("/places/download", methods=["POST"])
def places_download():
    """Download the official FINESS file once (found by the data.gouv.fr MCP server), in the background."""
    if finess.STATUS["state"] != "working":
        threading.Thread(target=finess.build, daemon=True).start()
        finess.STATUS.update(state="working", step="find", percent=0, error=None)
    return jsonify(finess.STATUS)


@app.route("/places/status")
def places_status():
    return jsonify(finess.STATUS)

# =====================================================================
# The family doctor's details, from the OFFICIAL directory (Annuaire Santé, ANS)
# =====================================================================
@app.route("/patient/<patient_id>/family-doctor")
def family_doctor_details(patient_id):
    """Looks for the family doctor named in the report, in the official directory.
    Needs the free key ESANTE_API_KEY. Without it, the page shows the link to the official directory."""
    con = db.connect()
    record = db.get_patient_record(con, patient_id)
    con.close()
    name = ((record or {}).get("stay") or {}).get("family_doctor")
    if not name:
        return jsonify({"found": False, "reason": "no_name"})
    words = name.replace("Dr ", "").split()
    try:
        result = official.find_professional(words[-1], words[0] if len(words) > 1 else None)
    except official.SourceError as error:
        return jsonify({"found": False, "reason": "source", "detail": str(error),
                        "directory": "https://annuaire.esante.gouv.fr"})
    phones = [ph for person in result["data"] for w in person["workplaces"] for ph in w["phones"]]
    return jsonify({"found": bool(result["data"]), "people": result["data"], "phones": phones,
                    "source": result["source"], "url": result["url"], "retrieved_on": result["retrieved_on"]})



# This runs the website when you type "python app.py"
if __name__ == "__main__":
    # With debug=True, Flask starts the app twice (one watches the files): start the automatic round only once
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_automatic_rounds()
    # The reloader watches only OUR files (not Python's own folders: on Windows it restarted for nothing)
    app.run(debug=True, exclude_patterns=["*\\Lib\\*", "*/lib/*", "*site-packages*", "*WindowsApps*"])