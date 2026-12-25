"""
make_report.py : makes FICTIONAL discharge reports (PDF), written the way our app reads them.

Each report has a fictional patient, a department, medicines and follow-up instructions.
The dates are around TODAY (discharged a few days ago), so the tasks are in the coming days and weeks.
Everything is invented: names, hospitals, phone numbers (555 / 01 99 00 = fiction ranges).

Run (in the MLB folder):
  python make_report.py                      -> 1 report in English
  python make_report.py --count 5            -> 5 reports
  python make_report.py --lang fr            -> in French
  python make_report.py --department surgery -> cardiology | surgery | pneumology | diabetes
  python make_report.py --count 5 --add-to-db -> AND put the patients in the app's database at once
The PDF files go in samples/generated/. Then: app -> "Import my discharge report".

--add-to-db: the generator KNOWS the tasks it wrote, so the patients go in the database without the AI
(fast, for a demo with many patients). The dates are computed by the SAME code as the app
(extraction.read_due_date), and the document is saved too, so "Check the report" works.

Needs: pip install reportlab
"""

import argparse
import os
import random
from datetime import date, timedelta

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "samples", "generated")

FIRST_NAMES = {"F": ["Emma", "Olivia", "Sophie", "Claire", "Laura", "Nadia", "Julie", "Sarah"],
               "M": ["James", "Thomas", "Daniel", "Paul", "Karim", "Lucas", "Michael", "Hugo"]}
LAST_NAMES = ["Wilson", "Martin", "Bernard", "Garcia", "Moreau", "Taylor", "Lambert", "Dubois", "Petit", "Roux"]
DOCTORS = ["Sarah Miller", "Anne Fictive", "David Laurent", "Ines Morel", "Peter Brown", "Marc Leroy"]

# Each department: reason, hospital course, medicines (name, dose, when) and follow-up instructions.
# {date} is replaced by a real date (an appointment), the other sentences use "in X days/weeks/months".
DEPARTMENTS = {
    "cardiology": {
        "name": {"en": "Cardiology", "fr": "Cardiologie"},
        "reason": {"en": "Heart failure with shortness of breath and swollen legs.",
                   "fr": "décompensation cardiaque avec essoufflement et œdèmes des jambes."},
        "course": {"en": "Good improvement with diuretic treatment. Weight loss of 4 kg during the stay.",
                   "fr": "Évolution favorable sous diurétiques. Perte de poids de 4 kg."},
        "meds": [("Furosemide", "Furosémide", "40 mg", "morning"), ("Bisoprolol", "Bisoprolol", "2.5 mg", "morning_evening"),
                 ("Ramipril", "Ramipril", "2.5 mg", "evening"), ("Apixaban", "Apixaban", "5 mg", "morning_evening")],
        "follow": [
            {"type": "monitoring", "task_fr": "Se peser tous les matins", "task_en": "Weigh yourself every morning", "en": "Weigh yourself every morning and write down your weight.", "fr": "Surveillance du poids tous les matins."},
            {"type": "test", "task_fr": "Prise de sang : créatinine et kaliémie", "task_en": "Blood test: kidney function and potassium", "en": "Blood test (kidney function and potassium) in 1 week at your local laboratory.",
             "fr": "Prise de sang (créatinine, kaliémie) dans 1 semaine au laboratoire."},
            {"type": "appointment", "task_fr": "Consultation de cardiologie", "task_en": "Cardiology appointment", "en": "Follow-up appointment with the cardiologist on {date}.", "fr": "Consultation de cardiologie le {date}."},
            {"type": "test", "task_fr": "Échographie cardiaque", "task_en": "Heart ultrasound check", "en": "Echocardiography in 3 months to check the heart function.",
             "fr": "Échographie cardiaque de contrôle dans 3 mois."},
        ],
    },
    "surgery": {
        "name": {"en": "General Surgery", "fr": "Chirurgie digestive"},
        "reason": {"en": "Acute appendicitis.", "fr": "appendicite aiguë."},
        "course": {"en": "Appendectomy without complications. Pain well controlled.",
                   "fr": "Appendicectomie sans complication. Douleurs bien contrôlées."},
        "meds": [("Amoxicillin", "Amoxicilline", "1 g", "three_times"), ("Paracetamol", "Paracétamol", "1 g", "as_needed"),
                 ("Enoxaparin", "Énoxaparine", "4000 UI", "evening")],
        "follow": [
            {"type": "home_care", "task_fr": "Pansement par l'infirmière", "task_en": "Nurse visit for the dressing", "en": "Nurse visit at home in 2 days to change the dressing.", "fr": "Soins infirmiers à domicile dans 2 jours pour le pansement."},
            {"type": "home_care", "task_fr": "Retrait des fils", "task_en": "Removal of the stitches", "en": "Removal of the stitches in 10 days by the nurse.", "fr": "Ablation des fils dans 10 jours par l'infirmière."},
            {"type": "appointment", "task_fr": "Consultation avec le chirurgien", "task_en": "Appointment with the surgeon", "en": "Follow-up appointment with the surgeon on {date}.", "fr": "Consultation avec le chirurgien le {date}."},
        ],
    },
    "pneumology": {
        "name": {"en": "Pneumology", "fr": "Pneumologie"},
        "reason": {"en": "Pneumonia of the right lung.", "fr": "pneumopathie du poumon droit."},
        "course": {"en": "Good response to antibiotics. No more fever since 3 days.",
                   "fr": "Bonne évolution sous antibiotiques. Apyrexie depuis 3 jours."},
        "meds": [("Amoxicillin", "Amoxicilline", "1 g", "three_times"), ("Salbutamol", "Salbutamol", "100 µg", "as_needed")],
        "follow": [
            {"type": "test", "task_fr": "Radiographie pulmonaire", "task_en": "Chest X-ray", "en": "Chest X-ray in 6 weeks to check the lung.", "fr": "Radiographie pulmonaire de contrôle dans 6 semaines."},
            {"type": "test", "task_fr": "Prise de sang : CRP", "task_en": "Blood test: CRP", "en": "Blood test (CRP) in 1 week.", "fr": "Prise de sang (CRP) dans 1 semaine."},
            {"type": "appointment", "task_fr": "Consultation de pneumologie", "task_en": "Pneumology appointment", "en": "Follow-up appointment with the pneumologist on {date}.", "fr": "Consultation de pneumologie le {date}."},
            {"type": "home_care", "task_fr": "Kinésithérapie respiratoire", "task_en": "Breathing physiotherapy", "en": "Physiotherapy twice a week for 1 month.", "fr": "Kinésithérapie respiratoire deux fois par semaine pendant 1 mois."},
        ],
    },
    "diabetes": {
        "name": {"en": "Endocrinology", "fr": "Endocrinologie"},
        "reason": {"en": "Unbalanced type 2 diabetes.", "fr": "diabète de type 2 déséquilibré."},
        "course": {"en": "Insulin started. Blood sugar is better at the end of the stay.",
                   "fr": "Mise en place d'une insuline. Glycémies améliorées en fin de séjour."},
        "meds": [("Metformin", "Metformine", "1000 mg", "morning_evening"), ("Insulin glargine", "Insuline glargine", "14 UI", "evening"),
                 ("Atorvastatin", "Atorvastatine", "20 mg", "evening")],
        "follow": [
            {"type": "monitoring", "task_fr": "Mesurer la glycémie le matin", "task_en": "Check your blood sugar every morning", "en": "Check your blood sugar every morning before breakfast.", "fr": "Surveillance de la glycémie tous les matins à jeun."},
            {"type": "test", "task_fr": "Prise de sang : HbA1c", "task_en": "Blood test: HbA1c", "en": "Blood test (HbA1c) in 3 months.", "fr": "Prise de sang (HbA1c) dans 3 mois."},
            {"type": "test", "task_fr": "Fond d'œil", "task_en": "Eye examination", "en": "Eye examination in 2 months.", "fr": "Fond d'œil dans 2 mois."},
            {"type": "appointment", "task_fr": "Consultation de diabétologie", "task_en": "Diabetes appointment", "en": "Follow-up appointment with the diabetologist on {date}.", "fr": "Consultation de diabétologie le {date}."},
        ],
    },
}

WHEN = {"morning": {"en": "in the morning", "fr": "le matin"},
        "evening": {"en": "in the evening", "fr": "le soir"},
        "morning_evening": {"en": "morning and evening", "fr": "matin et soir"},
        "three_times": {"en": "morning, noon and evening", "fr": "matin, midi et soir"},
        "as_needed": {"en": "up to three times a day as needed for pain", "fr": "jusqu'à 3 fois par jour si douleur"}}

TITLES = {
    "en": {"doc": "DISCHARGE SUMMARY", "patient": "Patient Information:", "name": "Name", "birth": "Date of Birth",
           "admission": "Admission Date", "discharge": "Discharge Date", "gp": "Family doctor",
           "reason": "Reason for admission:", "course": "Hospital Course:", "meds": "Medications Prescribed:",
           "follow": "Discharge Instructions:", "warning": "Signs of Concern:",
           "warning_text": "If you feel worse, have chest pain or strong shortness of breath, call 15 (or 112).",
           "secretary": "Secretary", "signed": "Signed by", "new": "(new)", "fiction": "FICTIONAL document - student project - all names, numbers and places are invented."},
    "fr": {"doc": "COMPTE RENDU D'HOSPITALISATION", "patient": "Patient :", "name": "Nom", "birth": "Date de naissance",
           "admission": "Date d'entrée", "discharge": "Date de sortie", "gp": "Médecin traitant",
           "reason": "Motif d'hospitalisation :", "course": "Évolution :", "meds": "Traitement de sortie :",
           "follow": "Devenir :", "warning": "Signes d'alerte :",
           "warning_text": "En cas d'aggravation, de douleur thoracique ou d'essoufflement important : appeler le 15 (ou 112).",
           "secretary": "Secrétariat", "signed": "Signataire", "new": "(nouveau)", "fiction": "Document FICTIF - projet étudiant - noms, numéros et lieux inventés."},
}
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December"]


def write_date(day, lang):
    """English: "December 12, 2026" ; French: "12/12/2026" (both are read by extraction.py)"""
    return f"{MONTHS_EN[day.month - 1]} {day.day}, {day.year}" if lang == "en" else day.strftime("%d/%m/%Y")


def make_one(number, lang, department=None, seed=None):
    rng = random.Random(seed)
    key = department or rng.choice(list(DEPARTMENTS))
    dep = DEPARTMENTS[key]
    t = TITLES[lang]
    sex = rng.choice("FM")
    first, last = rng.choice(FIRST_NAMES[sex]), rng.choice(LAST_NAMES)
    doctor, gp = rng.sample(DOCTORS, 2)
    discharge = date.today() - timedelta(days=rng.randint(2, 6))
    admission = discharge - timedelta(days=rng.randint(3, 9))
    birth = date(rng.randint(1940, 1985), rng.randint(1, 12), rng.randint(1, 28))
    appointment = discharge + timedelta(days=rng.randint(20, 35))
    hour = rng.choice(["09:30", "10:30", "14:00", "15:30"]) if lang == "en" else rng.choice(["9h30", "10h30", "14h00", "15h30"])
    phone = f"(555) 010-{rng.randint(1000, 9999)}" if lang == "en" else f"01 99 00 {rng.randint(10, 99)} {rng.randint(10, 99)}"

    os.makedirs(FOLDER, exist_ok=True)
    path = os.path.join(FOLDER, f"report_{number}_{key}_{first}_{last}_{lang}.pdf")
    c = canvas.Canvas(path, pagesize=A4)
    c.setTitle(f"{t['doc']} - FICTIONAL")
    width, height = A4
    navy = HexColor("#1f3a5f")
    y = [height - 122]

    def line(text, size=10.5, bold=False, gap=15, color="#111111"):
        c.setFillColor(HexColor(color))
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        c.drawString(56, y[0], text)
        y[0] -= gap

    def title(text):
        y[0] -= 6
        line(text, 11.5, True, 16, "#1f3a5f")

    # header band
    c.setFillColor(navy)
    c.rect(0, height - 92, width, 92, fill=1, stroke=0)
    c.setFillColor(HexColor("#ffffff"))
    c.setFont("Helvetica-Bold", 16)
    hospital = "RIVERSIDE GENERAL HOSPITAL (FICTIONAL)" if lang == "en" else "CENTRE HOSPITALIER DÉMO (FICTIF)"
    c.drawString(56, height - 44, hospital)
    c.setFont("Helvetica", 10.5)
    c.drawString(56, height - 62, (f"{dep['name']['en']} Department" if lang == "en" else f"Service de {dep['name']['fr']}"))
    c.drawString(56, height - 77, ("Phone: " if lang == "en" else "Téléphone : ") + phone)

    line(t["doc"], 15, True, 24, "#1f3a5f")
    title(t["patient"])
    if lang == "en":
        line(f"{t['name']}: {first} {last}")
    elif sex == "F":
        line(f"Madame {first} {last.upper()}, née le {write_date(birth, lang)}")
    else:
        line(f"Monsieur {first} {last.upper()}, né le {write_date(birth, lang)}")
    if lang == "en":
        line(f"{t['birth']}: {write_date(birth, lang)}")
        line(f"{t['admission']}: {write_date(admission, lang)}")
        line(f"{t['discharge']}: {write_date(discharge, lang)}")
        line(f"{t['gp']}: Dr. {gp}")
    else:
        line(f"Hospitalisé{'e' if sex == 'F' else ''} du {write_date(admission, lang)} au {write_date(discharge, lang)}.")
        line(f"{t['gp']} : Dr {gp}")

    title(t["reason"])
    line(dep["reason"][lang])
    title(t["course"])
    line(dep["course"][lang])

    title(t["meds"])
    for i, (name_en, name_fr, dose, when) in enumerate(dep["meds"]):
        name = name_en if lang == "en" else name_fr
        new = f" {t['new']}" if i == 1 else ""            # the 2nd medicine is a new one
        line(f"{name} {dose} {WHEN[when][lang]}{new}" if lang == "en" else f"- {name} {dose} {WHEN[when][lang]}{new}")

    title(t["follow"])
    written = []                                          # (instruction, the sentence written in the PDF)
    for item in dep["follow"]:
        text = item[lang]
        if "{date}" in text:
            text = text.replace("{date}", write_date(appointment, lang) + (" at " if lang == "en" else " à ") + hour)
        line(text)
        written.append((item, text))

    title(t["warning"])
    line(t["warning_text"])
    y[0] -= 10
    line(f"{t['secretary']}: {phone}" if lang == "en" else f"{t['secretary']} : {phone}")
    line(f"{t['signed']}: Dr. {doctor}" if lang == "en" else f"{t['signed']} : Dr {doctor}")
    c.setFont("Helvetica", 8)
    c.setFillColor(HexColor("#777777"))
    c.drawString(56, 36, t["fiction"])
    c.save()
    record = {"patient": {"first_name": first, "last_name": last if lang == "en" else last.upper(), "sex": sex},
              "stay": {"department": dep["name"][lang], "discharge_date": discharge.isoformat(),
                       "reason": dep["reason"][lang], "hospital_phone": phone, "doctor_name": "Dr " + doctor,
                       "other_doctors": [], "family_doctor": "Dr " + gp},
              "medications": [{"name": name_en if lang == "en" else name_fr,
                               "dosage": f"{dose} {WHEN[when][lang]}" + (f" {t['new']}" if i == 1 else ""),
                               "category": "new" if i == 1 else "discharge"}
                              for i, (name_en, name_fr, dose, when) in enumerate(dep["meds"])],
              "tasks": [], "rejected": []}
    for item, sentence in written:
        record["tasks"].append({"type": item["type"], "description": item["task_" + lang],
                                "description_en": item["task_en"], "source_sentence": sentence})
    return path, record


def add_to_database(path, record):
    """Put one generated patient in the app's database, with his document (for "Check the report")."""
    import json
    import db
    import extraction
    import scan
    for task in record["tasks"]:            # the dates: computed by the same code as the app
        task["due_date"], task["due_text"] = extraction.read_due_date(task["source_sentence"],
                                                                      record["stay"]["discharge_date"])
    scan_id = scan.new_scan_id()
    os.makedirs(scan.SCAN_FOLDER, exist_ok=True)
    lines, width, height = scan.read_pdf(path, os.path.join(scan.SCAN_FOLDER, scan_id + ".png"))
    with open(os.path.join(scan.SCAN_FOLDER, scan_id + ".json"), "w", encoding="utf-8") as f:
        json.dump({"photo": scan_id + ".png", "lines": lines, "width": width, "height": height, "source": "pdf"},
                  f, ensure_ascii=False)
    con = db.connect()
    db.save_record(con, record, "scan-" + scan_id)
    con.close()


def main():
    parser = argparse.ArgumentParser(description="Make fictional discharge reports (PDF) for the app.")
    parser.add_argument("--count", type=int, default=1, help="how many reports (default 1)")
    parser.add_argument("--lang", choices=["en", "fr"], default="en", help="language (default en)")
    parser.add_argument("--department", choices=list(DEPARTMENTS), help="always this department")
    parser.add_argument("--add-to-db", action="store_true", help="also put the patients in the app's database")
    args = parser.parse_args()
    used = set()                                         # no 2 patients with the same name
    if args.add_to_db:
        import db
        con = db.connect()
        used = {(x["first_name"], x["last_name"].upper()) for x in db.list_patients(con)}
        con.close()
    for number in range(1, args.count + 1):
        for attempt in range(30):
            path, record = make_one(number, args.lang, args.department)
            name = (record["patient"]["first_name"], record["patient"]["last_name"].upper())
            if name not in used:
                break
            os.remove(path)
        used.add(name)
        print("Saved:", path)
        if args.add_to_db:
            add_to_database(path, record)
            print(f"  + in the database: {record['patient']['first_name']} {record['patient']['last_name']}, "
                  f"{len(record['tasks'])} tasks, {len(record['medications'])} medicines")


if __name__ == "__main__":
    main()