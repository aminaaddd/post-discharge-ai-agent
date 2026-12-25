"""
load_parhaf.py : fill the app's database with REAL dataset reports (PARHAF, Health Data Hub).

PARHAF = fictional French discharge reports written by doctors and researchers (Hugging Face).
For each report:
  1. MOVE THE DATES: the stay is moved so that the patient left the hospital a few days ago
     (the same number of days is added to every date of the text, except the birth date).
     So the tasks are in the coming days and weeks, not "late" by years.
  2. READ IT with the app's code (extraction.analyze): regex + Qwen (Ollama) + proof sentence check.
  3. MAKE A PAGE of the text (a PDF drawn as an image), so "Check the report" works for this patient.
  4. SAVE it in the database.

It is slow: Qwen reads each report (1 to 3 minutes on a laptop without graphics card).
You can stop it (Ctrl+C) and start it again: the reports already loaded are skipped.

Before:  python download_parhaf.py            (once: the reports go in PARHAF/standalone/)
         Ollama open (the model qwen2.5:7b)
Run:     python load_parhaf.py                         -> 5 reports
         python load_parhaf.py --count 10              -> 10 reports
         python load_parhaf.py --department CARDIOLOGIE
         python load_parhaf.py --reset --count 5       -> delete the database first, then load 5
"""

import argparse
import json
import os
import random
import re
from datetime import date, timedelta

import db
import extraction
import scan

FOLDER = os.path.dirname(os.path.abspath(__file__))
PARHAF_FOLDER = os.path.join(FOLDER, "PARHAF", "standalone")
DONE_FILE = os.path.join(FOLDER, "data", "parhaf_loaded.json")     # the files already loaded

DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b")      # 12/03/2025 or 12/03/25
BIRTH = re.compile(r"(n[ée]e?|naissance|DDN)\W{0,3}(le)?\s*$", re.I)


def move_dates(text, days):
    """Add the same number of days to every date dd/mm/yyyy of the text, except a birth date."""
    def move(match):
        before = text[max(0, match.start() - 20):match.start()]
        if BIRTH.search(before):
            return match.group(0)                    # "née le 12/03/1956" stays the same
        found = read_date(match)
        if found is None:
            return match.group(0)                    # not a real date: we do not touch it
        return (found + timedelta(days=days)).strftime("%d/%m/%Y")
    return DATE.sub(move, text)


def read_date(match):
    """A dd/mm/yyyy (or dd/mm/yy) match -> a date, or None if it is not a real date."""
    year = int(match.group(3))
    if year < 100:
        year += 2000                                 # "25" -> 2025
    try:
        return date(year, int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None


def stay_date(text):
    """The date of the stay, to move all the dates from it.
    1) the discharge date found by the app's code, if there is one;
    2) otherwise the FIRST date of the recent dates of the letter (often the admission),
       not a birth date, and not an old history date (more than 1 year before the last date)."""
    stay = extraction.read_stay(text[:1500], extraction.split_sections(text))
    if stay.get("discharge_date"):
        return date.fromisoformat(stay["discharge_date"])
    dates = []
    for match in DATE.finditer(text):
        before = text[max(0, match.start() - 20):match.start()]
        found = read_date(match)
        if found and not BIRTH.search(before):
            dates.append(found)
    if not dates:
        return None
    last = max(dates)
    return min(d for d in dates if d >= last - timedelta(days=365))


def make_page(text, pdf_path):
    """Write the report text in a simple PDF (A4, several pages if needed)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    import textwrap
    page = canvas.Canvas(pdf_path, pagesize=A4)
    width, height = A4
    y = height - 50
    for paragraph in text.splitlines():
        for line in (textwrap.wrap(paragraph, 95) or [""]):
            if y < 50:                               # new page
                page.showPage()
                y = height - 50
            page.setFont("Helvetica", 9.5)
            page.drawString(46, y, line)
            y -= 12.5
    page.save()


def load_one(file_path, ai_model, rng):
    with open(file_path, encoding="utf-8") as f:
        text = f.read()

    # 1. Move the dates: the discharge becomes "a few days ago"
    normal = extraction.words_to_number_dates(text)             # "12 mars 2024" -> "12/03/2024"
    target = date.today() - timedelta(days=rng.randint(2, 7))
    anchor = stay_date(normal)
    if anchor:
        days = (target - anchor).days
        normal = move_dates(normal, days)

    # 2. Read it (the same code as the app: regex + Qwen + proof check)
    record = extraction.analyze(normal, ai_model)
    if not record["stay"].get("discharge_date"):                # no date in the text: we choose one
        record["stay"]["discharge_date"] = target.isoformat()
        for task in record["tasks"]:
            task["due_date"], task["due_text"] = extraction.choose_due_date(
                task["due_text"], task["source_sentence"], record["stay"]["discharge_date"])

    # 3. A page of the text, for "Check the report"
    scan_id = scan.new_scan_id()
    os.makedirs(scan.SCAN_FOLDER, exist_ok=True)
    pdf_path = os.path.join(scan.SCAN_FOLDER, scan_id + ".pdf")
    make_page(normal, pdf_path)
    lines, width, height = scan.read_pdf(pdf_path, os.path.join(scan.SCAN_FOLDER, scan_id + ".png"), max_pages=3)
    os.remove(pdf_path)
    with open(os.path.join(scan.SCAN_FOLDER, scan_id + ".json"), "w", encoding="utf-8") as f:
        json.dump({"photo": scan_id + ".png", "lines": lines, "width": width, "height": height, "source": "pdf"},
                  f, ensure_ascii=False)

    # 4. Save it
    con = db.connect()
    patient_id, _ = db.save_record(con, record, "scan-" + scan_id)
    con.close()
    return patient_id, record


def main():
    parser = argparse.ArgumentParser(description="Fill the database with PARHAF reports (dates moved to today).")
    parser.add_argument("--count", type=int, default=5, help="how many NEW reports (default 5)")
    parser.add_argument("--department", help="only one specialty, e.g. CARDIOLOGIE")
    parser.add_argument("--folder", default=PARHAF_FOLDER, help="where the PARHAF .txt files are")
    parser.add_argument("--reset", action="store_true", help="delete the database first (the demo patient comes back by itself)")
    args = parser.parse_args()

    if args.reset:
        for old in [os.path.join(FOLDER, "post_discharge.db"), DONE_FILE]:
            if os.path.exists(old):
                os.remove(old)
        print("Database deleted. Loading again...")

    files = extraction.find_reports(args.folder, args.department)
    if not files:
        print("No PARHAF report found in", args.folder, "-> first run:  python download_parhaf.py")
        return
    done = []
    if os.path.exists(DONE_FILE):
        with open(DONE_FILE, encoding="utf-8") as f:
            done = json.load(f)
    todo = [f for f in files if os.path.basename(f) not in done][:args.count]
    print(f"{len(files)} reports in the dataset, {len(done)} already loaded, {len(todo)} to load now.")

    from llm_extractor import LocalExtractor
    ai_model = LocalExtractor()
    rng = random.Random()
    for number, file_path in enumerate(todo, start=1):
        name = os.path.basename(file_path)
        print(f"[{number}/{len(todo)}] {name}: Qwen is reading... (1 to 3 minutes)", flush=True)
        patient_id, record = load_one(file_path, ai_model, rng)
        p = record["patient"]
        print(f"   -> {p.get('first_name')} {p.get('last_name')} ({patient_id}): {len(record['tasks'])} tasks, "
              f"{len(record['medications'])} medicines, discharged {record['stay']['discharge_date']}")
        for task in record["tasks"]:
            print("      -", task["description_en"], "|", task["due_date"] or task["due_text"] or "no date")
        done.append(name)
        os.makedirs(os.path.dirname(DONE_FILE), exist_ok=True)
        with open(DONE_FILE, "w", encoding="utf-8") as f:       # saved after EACH report (Ctrl+C is safe)
            json.dump(done, f, ensure_ascii=False)
    print("Done. Open the app: the patients are on the home page.")


if __name__ == "__main__":
    main()