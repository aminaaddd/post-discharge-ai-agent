r"""
extraction.py : read the discharge reports and save them in the database.

For each report (.txt file), we do 6 steps:
  1. Cut the report into sections (Motif, Traitement de sortie, Conclusion...)
  2. Read the patient and the stay       -> with simple rules (code)
  3. Read the medications                -> with simple rules (code)
  4. Find the follow-up tasks            -> a free AI model on your computer (llm_extractor.py)
     then compute the dates              -> with simple rules (code)
  5. Save everything                     -> db.py
  6. Check the tasks with the knowledge base -> checks.py (a doctor verifies what may be missing)

The rule of the project: we COPY what is written, we never guess.
Every task keeps the exact sentence it comes from.

How to run it (in Git Bash):
  python extraction.py PARHAF/standalone --department CARDIOLOGIE --limit 5
  python extraction.py PARHAF/standalone --limit 0        (all the reports)
  python extraction.py one_report.txt                     (only one file)

A word about "re" (regular expressions):
  re is a Python tool to find patterns in text.
  Examples of symbols you will see below:
    \d     = a digit (0-9)          \d{1,2} = 1 or 2 digits
    \s     = a space                \s+     = one or more spaces
    [ée]   = é or e                 ?       = the thing before is optional
    ^      = start of the line      \b      = start or end of a word
    a|b    = a or b                 (...)   = a part we want to keep
  re.I means "don't care about upper or lower case".
"""

import argparse                       # to read the options typed in the terminal
import glob                           # to find files in folders
import os                             # to work with file paths
import re                             # to find patterns in text
from datetime import date, timedelta  # to compute dates

import checks                                   # our file with the checks (knowledge base)
import db                                       # our file that talks to the database
from llm_extractor import LocalExtractor        # our file that talks to the AI model (Ollama)


# =====================================================================
# STEP 1. Cut the report into sections
# =====================================================================
# Each section starts with a title. The reports are in French,
# so the titles are French. For each section: (our name, pattern of the title)
SECTION_TITLES = [
    ("reason",         r"^motif"),                                   # Motif d'hospitalisation
    ("history",        r"^ant[ée]c[ée]dents?|^allergies?"),          # Antécédents
    ("lifestyle",      r"^mode de vie|^habitus"),                    # Mode de vie
    ("admission_meds", r"^traitements? (habituels?|personnels?|[àa] l'entr[ée]e|d'entr[ée]e)"),  # Traitement à l'entrée
    ("story",          r"^histoire de la maladie"),                  # Histoire de la maladie
    ("exams",          r"^examens? (compl[ée]mentaires?|biologiques?)|^biologie\b|^imagerie\b"),
    ("clinical",       r"^cliniquement|^examen clinique"),
    ("evolution",      r"^[ée]volution"),                            # Évolution
    ("discharge_meds", r"^traitements? (de|[àa] la) sortie|^ordonnance de sortie"),   # Traitement de sortie
    ("conclusion",     r"^conclusion|^synth[èe]se"),
    ("follow_up",      r"^suites?\b|^devenir|^projet|^suivi\b|^consignes|^rendez-vous"),
]


def clean_line(line):
    """Remove the bullet points and the extra spaces of a line."""
    line = line.replace(" ", " ")                # special "non-breaking" space -> normal space
    line = re.sub(r"^\s*[-•*·]+\s*", "", line)        # remove "- " or "• " at the start
    line = re.sub(r"\s+", " ", line)                  # many spaces -> one space
    return line.strip()


def find_section_title(line):
    """If this line is a section title, return the section name. Otherwise return None."""
    title = line.split(":")[0]          # "Motif d'hospitalisation : C2..." -> "Motif d'hospitalisation "
    if len(title) >= 90:                # too long to be a title
        return None
    for section_name, pattern in SECTION_TITLES:
        if re.search(pattern, title, re.I):
            return section_name
    return None


def split_sections(text):
    """Cut the report into sections.
    Return a list of (section name, line). Lines before the first title are in "header"."""
    result = []
    current_section = "header"
    previous_line_was_empty = True

    for raw_line in text.splitlines():
        line = clean_line(raw_line)

        # Empty line: remember it, and go to the next line
        if line == "":
            previous_line_was_empty = True
            continue

        # Sometimes a sentence is cut in two lines. If this line starts with a
        # lowercase letter and the line before did not end with "." ":" or ";",
        # we glue it to the line before.
        if not previous_line_was_empty and len(result) > 0 and line[0].islower():
            last_section, last_line = result[-1]
            if not last_line.endswith((".", ":", ";")):
                result[-1] = (last_section, last_line + " " + line)
                continue

        previous_line_was_empty = False

        # Is this line a section title?
        section_name = find_section_title(line)
        if section_name is not None:
            current_section = section_name
            # Sometimes there is text after the title, on the same line:
            # "Motif d'hospitalisation : C2 CARBOPLATINE" -> keep "C2 CARBOPLATINE"
            if ":" in line:
                rest = clean_line(line.split(":", 1)[1].lstrip(":"))
                if rest != "":
                    result.append((current_section, rest))
            continue

        # Normal line: keep it, with the name of its section
        result.append((current_section, line))

    return result


# =====================================================================
# STEP 2. Dates
# =====================================================================
MONTHS = {"janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6,
          "juillet": 7, "août": 8, "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11,
          "décembre": 12, "decembre": 12}
MONTH_NAMES = "|".join(MONTHS)          # "janvier|février|fevrier|mars|..."

# Words for numbers: "dans un mois", "dans trois semaines"
NUMBER_WORDS = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5,
                "six": 6, "huit": 8, "dix": 10, "quinze": 15}

# Patterns of dates we can find in a sentence
FULL_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")       # 23/11/2026
SHORT_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})\b(?!/)")             # 23/11 (no year)
IN_X_TIME = re.compile(                                              # dans 3 semaines, dans un mois
    r"\b(?:dans|d'ici|sous|[àa])\s+(?:les\s+|la\s+|le\s+)?"
    r"(\d+|un|une|deux|trois|quatre|cinq|six|huit|dix|quinze)\s+(jours?|semaines?|mois|ans?)\b", re.I)
DAY_J = re.compile(r"\b[àa]?\s*J\s?\+?\s?(\d+)\b")                   # à J10 (= 10 days after)
AFTER_SOMETHING = re.compile(                                        # après 4 cycles (no date possible)
    r"\b(apr[èe]s\s+(?:\d+|la|le|les|chaque)\s+[\wéèêà]+|la veille de [\wéèêà ]+)", re.I)
HOUR = re.compile(r"\b(\d{1,2})\s?h\s?(\d{2})?\b")                   # 10h00, 14h


def words_to_number_dates(text):
    """Write dates in words with numbers, so they are easier to find:
       "du 3 au 7 mars 2025" -> "du 03/03/2025 au 07/03/2025"
       "le 1er avril 2025"   -> "le 01/04/2025" """

    # 1. "du 3 au 7 mars 2025"
    def replace_range(match):
        first_day = int(match.group(1))
        last_day = int(match.group(2))
        month = MONTHS[match.group(3).lower()]
        year = match.group(4)
        return f"du {first_day:02d}/{month:02d}/{year} au {last_day:02d}/{month:02d}/{year}"

    pattern = r"\bdu\s+(\d{1,2})(?:er)?\s+au\s+(\d{1,2})(?:er)?\s+(" + MONTH_NAMES + r")\s+(\d{4})"
    text = re.sub(pattern, replace_range, text, flags=re.I)

    # 2. "1er avril 2025"
    def replace_one_date(match):
        day = int(match.group(1))
        month = MONTHS[match.group(2).lower()]
        year = match.group(3)
        return f"{day:02d}/{month:02d}/{year}"

    pattern = r"\b(\d{1,2})(?:er)?\s+(" + MONTH_NAMES + r")\s+(\d{4})"
    return re.sub(pattern, replace_one_date, text, flags=re.I)


def to_iso_date(day, month, year):
    """(23, 11, 2026) -> "2026-11-23". Return None if the date is not valid."""
    try:
        year = int(year)
        if year < 100:              # "25" -> 2025
            year = year + 2000
        return date(year, int(month), int(day)).isoformat()
    except (ValueError, TypeError):
        return None


def read_due_date(sentence, discharge_date):
    """Find when a task must be done.
    Return (due_date, due_text):
      due_date = the computed date, like "2025-04-07" (or None if we can't compute it)
      due_text = the words from the report, like "dans 3 semaines"

    Examples (discharge on 2025-03-17):
      "le 23/11/2026 à 10h00" -> ("2026-11-23 10:00", "23/11/2026")
      "dans 3 semaines"       -> ("2025-04-07", "dans 3 semaines")
      "après 4 cycles"        -> (None, "après 4 cycles")
    """
    if discharge_date:
        discharge = date.fromisoformat(discharge_date)
    else:
        discharge = None

    sentence = words_to_number_dates(sentence)

    # Case 1: a full date, like 23/11/2026 (maybe with an hour)
    match = FULL_DATE.search(sentence)
    if match:
        iso = to_iso_date(match.group(1), match.group(2), match.group(3))
        hour = HOUR.search(sentence[match.end():])        # look for an hour after the date
        if iso and hour:
            minutes = hour.group(2) or "00"
            iso = iso + f" {int(hour.group(1)):02d}:{minutes}"
        return iso, match.group(0)

    # Case 2: a date without year, like 23/11 -> we use the year of the discharge
    match = SHORT_DATE.search(sentence)
    if match and discharge:
        return to_iso_date(match.group(1), match.group(2), discharge.year), match.group(0)

    # Case 3: "dans 3 semaines" -> discharge date + 21 days
    match = IN_X_TIME.search(sentence)
    if match:
        number = match.group(1).lower()
        if number.isdigit():
            number = int(number)
        else:
            number = NUMBER_WORDS.get(number, 1)

        unit = match.group(2).lower()
        if unit.startswith("j"):            # jour(s)
            days = number
        elif unit.startswith("s"):          # semaine(s)
            days = number * 7
        elif unit.startswith("m"):          # mois
            days = number * 30
        else:                               # an(s)
            days = number * 365

        if discharge:
            return (discharge + timedelta(days=days)).isoformat(), match.group(0)
        return None, match.group(0)

    # Case 4: "à J10" -> discharge date + 10 days
    match = DAY_J.search(sentence)
    if match and discharge:
        return (discharge + timedelta(days=int(match.group(1)))).isoformat(), match.group(0).strip()

    # Case 5: "après 4 cycles" -> we keep the words, but we can't compute a date
    match = AFTER_SOMETHING.search(sentence)
    if match:
        return None, match.group(0)

    # No time found
    return None, None


# =====================================================================
# STEP 3. Medications
# =====================================================================
# A medicine name followed by a dose. Examples:
#   "Kardegic 75 mg", "Skenan LP 20 mg", "Liptruzet 10/80 mg",
#   "Insuline basale : 14 unités", "Patch de trinitrine 5 mg"
DRUG_WITH_DOSE = re.compile(
    r"((?:[Pp]atch de |[Cc]ollyre |[Ss]irop )?[A-Za-zÉÈéè][\wéèêëï\-]{3,}"      # the name
    r"(?:\s+(?:LP|LI|Protect|Spécial|[A-ZÉÈ]{2,}|[a-zéè]{4,}))?)"                # an optional 2nd word
    r"\s*:?\s+"                                                                   # space (and maybe ":")
    r"(\d+[,.]?\d*(?:/\d+[,.]?\d*)?\s*(?:mg|g|µg|mcg|UI|ml|mL|unit[ée]s?)(?:/m2)?\b)")  # the dose

# A word in CAPITAL letters (at least 4), like "PRIMPERAN"
CAPITAL_WORD = re.compile(r"\b([A-ZÉÈ][A-ZÉÈ0-9\-]{3,})\b")

# Words that show a line is a prescription: matin, soir, comprimé, par jour...
PRESCRIPTION_WORDS = re.compile(
    r"\b(matin|midi|soir|coucher|comprim[ée]s?|cp|g[ée]lules?|sachets?|ampoules?|bouffées?|"
    r"injections?|par jour|/j|fois)\b", re.I)

# Words that look like a medicine name but are not
NOT_DRUG_WORDS = ["dose", "doses", "puis", "avec", "matin", "midi", "soir", "soit", "dont", "environ",
                  "total", "posologie", "jusqu", "pendant", "chaque", "toutes", "perte", "poids", "prise"]

# Medical abbreviations in capitals that are not medicines
NOT_DRUG_ABBREVIATIONS = ["HTA", "NFS", "IRM", "TEP", "AUC", "FIGO", "BRCA", "RCP", "CIP", "SDI",
                          "BHA", "DCD", "ECG", "EFR", "TDM", "IDE"]


def read_medications(line):
    """Find all the medicines in a line.
    Return a list of (name, dosage). Example:
      "Kardegic 75 mg : 1 sachet le matin Bisoprolol 2,5 mg : matin et soir"
      -> [("Kardegic", "75 mg : 1 sachet le matin"), ("Bisoprolol", "2,5 mg : matin et soir")]"""

    # 1. Find every "name + dose" in the line
    matches = []
    for match in DRUG_WITH_DOSE.finditer(line):
        name = match.group(1)
        if name.upper() in NOT_DRUG_ABBREVIATIONS or name.lower() in NOT_DRUG_WORDS:
            continue
        matches.append(match)

    # 2. The dosage of a medicine goes from its dose to the start of the next medicine
    medicines = []
    for i in range(len(matches)):
        match = matches[i]
        if i + 1 < len(matches):
            end = matches[i + 1].start()       # start of the next medicine
        else:
            end = len(line)                    # end of the line
        dosage = line[match.start(2):end].strip(" .,;")
        dosage = re.sub(r"\s+(et|puis|,)$", "", dosage)       # "... soir et" -> "... soir"
        dosage = re.sub(r"\s+[\wéèê]+\s*:$", "", dosage)       # "... soir Insulinothérapie :" -> "... soir"
        medicines.append((match.group(1).strip(), dosage))

    if len(medicines) > 0:
        return medicines

    # 3. No dose in the line: we accept a word in CAPITALS only if the line is short
    #    and looks like a prescription ("PRIMPERAN matin et soir").
    #    This way, a diagnosis like "MINOCA" is not taken for a medicine.
    match = CAPITAL_WORD.search(line)
    if match and match.group(1) not in NOT_DRUG_ABBREVIATIONS and PRESCRIPTION_WORDS.search(line) and len(line) < 80:
        dosage = line[match.end():].strip(" .,:")
        if dosage == "":
            dosage = None
        return [(match.group(1), dosage)]

    return []


def medication_category(line, section):
    """Guess the category of a medicine from the words of its line."""
    if re.search(r"\bsi besoin\b|\bsb\b|\bsi douleurs?\b", line, re.I):
        return "as_needed"                        # "si besoin", "sb"
    if section == "admission_meds":
        return "usual"                            # what the patient took before the stay
    if re.search(r"\barr[êe]t\b|\bstop\b|\bsuspendu", line, re.I):
        return "stopped"                          # "arrêt de..."
    if re.search(r"\baugment|\bdiminu|\bmajor|\bmodifi", line, re.I):
        return "modified"                         # "augmentation de..."
    if re.search(r"\bintroduction\b|\bajout\b|\bnouveau\b|\bmise sous\b", line, re.I):
        return "new"                              # "introduction de..."
    return "discharge"                            # we don't know yet: compare_medications() decides


def first_word(name):
    """"Aspirine Protect" -> "aspirine" (to compare two medicine names)"""
    return name.split()[0].lower()


def first_number(text):
    """"2,5 mg matin" -> "2,5" (to compare two doses). Return None if no number."""
    match = re.search(r"\d+[,.]?\d*", text or "")
    if match:
        return match.group(0)
    return None


def compare_medications(lines):
    """Read the medicines before the stay and at discharge, and compare them:
      same medicine, same dose   -> "usual"
      same medicine, other dose  -> "modified"
      not there before           -> "new"
    Return the list of medicines at discharge."""
    before = []           # medicines at admission
    after = []            # medicines at discharge
    no_change = False     # True if the report says "Pas de modification du traitement"
    no_usual_drugs = False  # True if the report says the patient took NO medicine before

    # 1. Read all the medicines, section by section
    for section, line in lines:
        # "Il ne prend pas de traitement au quotidien" -> the patient took no medicine before
        if re.search(r"ne prend (aucun|pas de) traitement|aucun traitement|pas de traitement (habituel|au quotidien)",
                     line, re.I):
            no_usual_drugs = True

        if section == "discharge_meds" and re.search(
                r"pas de modification|traitement inchang|poursuite du traitement", line, re.I):
            no_change = True
            continue

        if section == "admission_meds" or section == "discharge_meds":
            for name, dosage in read_medications(line):
                medicine = {"name": name, "dosage": dosage, "category": medication_category(line, section)}
                if section == "admission_meds":
                    before.append(medicine)
                else:
                    after.append(medicine)

    # 2. Compare each discharge medicine with the admission list
    for medicine in after:
        if medicine["category"] != "discharge":
            continue                    # already known: as_needed, stopped...

        # Look for the same medicine in the admission list
        same_medicine_before = None
        for old in before:
            if first_word(old["name"]) == first_word(medicine["name"]):
                same_medicine_before = old
                break

        if same_medicine_before is None:
            if len(before) > 0 or no_usual_drugs:
                medicine["category"] = "new"           # it was not there before
            # if we know nothing about the medicines before, we can't compare: keep "discharge"
        elif first_number(same_medicine_before["dosage"]) == first_number(medicine["dosage"]):
            medicine["category"] = "usual"             # same dose
        else:
            medicine["category"] = "modified"          # other dose

    # 3. "Pas de modification" (or no discharge list): the usual medicines continue
    if no_change or len(after) == 0:
        names_after = []
        for medicine in after:
            names_after.append(first_word(medicine["name"]))
        usual_medicines = []
        for old in before:
            if first_word(old["name"]) not in names_after:
                usual_medicines.append(old)
        after = usual_medicines + after

    return after


# =====================================================================
# STEP 4. The patient and the stay
# =====================================================================
def read_patient(header):
    """Find the patient name and sex in the first lines.
    "Madame Valerianne Wolicki est hospitalisée..." -> Valerianne, Wolicki, F"""
    patient = {"last_name": None, "first_name": None, "sex": None}

    match = re.search(r"\b(Madame|Monsieur|Mme|Mr|M\.)\s+((?:[A-ZÉÈ][\wéèëïç\-]+\s?){1,4})", header)
    if match is None:
        return patient

    # Sex: Madame / Mme -> F, otherwise M
    if match.group(1).lower() in ("madame", "mme"):
        patient["sex"] = "F"
    else:
        patient["sex"] = "M"

    # Name: the words after Madame/Monsieur (we remove "est", "a", "née"...)
    words = []
    for word in match.group(2).split():
        if word.lower() not in ("est", "a", "née", "né"):
            words.append(word)

    if len(words) >= 2:
        patient["first_name"] = words[0]               # first word = first name
        patient["last_name"] = " ".join(words[1:])     # the rest = last name
    elif len(words) == 1:
        patient["last_name"] = words[0]

    return patient


# A French phone number: 04 66 68 30 00, 04.66.68.30.00, 0466683000 or +33 4 66 68 30 00
PHONE = re.compile(r"(?<!\d)(?:\+33\s?|0)[1-9](?:[\s.\-]?\d{2}){4}(?!\d)")


def read_phone(text):
    """The first French phone number written in the report, or None.
    We only COPY a number that is written: we never look for one on the internet."""
    match = PHONE.search(text)
    if match:
        return match.group(0)
    return None


# "Dr Flavien Stocker", "Dr BENICHOU", "Docteur Martin" (a name starts with a capital letter)
# [ \t]+ and not \s+: a name never goes on the next line ("Dr Anne Fictive" + new line + "Document")
DOCTOR = re.compile(r"\b(?:Dr\.?|Docteur)[ \t]+((?:[A-ZÉÈ][\w\-éèëïç']+)(?:[ \t]+[A-ZÉÈ][\w\-éèëïç']+){0,2})")


def read_doctors(text):
    """Find the doctors named in the report. We only COPY names that are written.
    Return (signing_doctor, other_doctors).
      signing doctor = the one after "Signataire :" (or the last doctor named at the end of the report)
      other doctors  = every other "Dr ..." of the report, without repeats"""
    names = []
    for match in DOCTOR.finditer(text):
        name = "Dr " + match.group(1).strip()
        if name not in names:
            names.append(name)

    signing = None
    match = re.search(r"(?:signataire|sign[ée] par|r[ée]dig[ée] par)\s*:?\s*" + DOCTOR.pattern, text, re.I)
    if match:
        signing = "Dr " + match.group(1).strip()
    else:
        # otherwise: a doctor named in the last lines (where reports are signed)
        end_names = ["Dr " + m.group(1).strip() for m in DOCTOR.finditer(text[-400:])]
        if end_names:
            signing = end_names[-1]

    others = [n for n in names if n != signing]
    return signing, others


def read_family_doctor(text):
    """The family doctor (médecin traitant), ONLY if the report writes it: "Médecin traitant : Dr Paul Modèle"."""
    match = re.search(r"m[ée]decin traitant\s*:?\s*" + DOCTOR.pattern, text, re.I)
    return "Dr " + match.group(1).strip() if match else None


def read_stay(header, lines):
    """Find the department, the discharge date and the reason of the stay."""
    stay = {"department": None, "discharge_date": None, "reason": None, "hospital_phone": None}
    header_with_number_dates = words_to_number_dates(header)

    # --- Department: "service de Cardiologie", "hôpital de jour de Cancérologie" ---
    match = re.search(r"(?:service|h[ôo]pital de jour) d[e']\s*([\wéèêÉÈ\- ]+?)"
                      r"(?:\s+le\b|\s+du\b|\s+pour\b|\s+[àa]\b|\s+depuis\b|$|\n|,|\.)",
                      header, re.I | re.M)
    if match:
        stay["department"] = match.group(1).strip()

    # --- Discharge date ---
    # a) "du 03/03/2025 au 07/03/2025" -> the second date
    match = re.search(r"\bdu\s+\d{1,2}/\d{1,2}/\d{2,4}\s+au\s+(\d{1,2}/\d{1,2}/\d{2,4})",
                      header_with_number_dates)
    # b) or "sortie le 07/03/2025"
    if match is None:
        match = re.search(r"(?:^\s*(?:date de )?sortie\b|\bsortie le\b)[^\d]{0,15}?(\d{1,2}/\d{1,2}/\d{2,4})",
                          header_with_number_dates, re.I | re.M)
    if match:
        day, month, year = match.group(1).split("/")
        stay["discharge_date"] = to_iso_date(day, month, year)
    else:
        # c) otherwise: the first date of the report that is not a birth date ("né le ...")
        for date_match in FULL_DATE.finditer(header_with_number_dates):
            text_before = header_with_number_dates[max(0, date_match.start() - 25):date_match.start()]
            is_birth_date = re.search(r"n[ée]\(?e?\)?\s*le\W*$", text_before, re.I)
            if not is_birth_date:
                stay["discharge_date"] = to_iso_date(date_match.group(1), date_match.group(2), date_match.group(3))
                break

    # --- Reason ---
    # a) the text of the "Motif" section
    for section, line in lines:
        if section == "reason":
            stay["reason"] = line
            return stay
    # b) no "Motif" title: look for "hospitalisé ... pour décompensation cardiaque"
    match = re.search(r"\b(?:hospitalis[ée]e?|admise?|adress[ée]e?|pris[e]? en charge)\b"
                      r"[^.\n]{0,80}?\bpour\s+([^.\n]{5,200})", header, re.I)
    if match:
        stay["reason"] = match.group(1).strip(" ,;")
    return stay


# Time words that are not a precise date, but still say WHEN:
# "prochainement", "tous les 15 jours", "bimensuellement", "avant la prochaine cure"...
VAGUE_TIME = re.compile(
    r"\b(prochainement|rapidement|bient[ôo]t|d[èe]s que possible|r[ée]guli[èe]rement|"
    r"quotidiennement|(?:tous|toutes) les (?:jours|matins|soirs|semaines|mois|\d+ \w+)|chaque (?:jour|matin|soir|semaine|mois)|"
    r"hebdomadaire|mensuel\w*|bimensuel\w*|"
    r"trimestriel\w*|annuel\w*|avant (la|le|les)|[àa] distance)\b", re.I)

# What the AI sometimes writes when there is NO time
EMPTY_WORDS = ["null", "none", "n/a", "na", "aucun", "aucune", "non précisé", "-", ""]


def choose_due_date(model_due_text, source_sentence, discharge_date):
    """Decide WHEN a task must be done. We don't trust the AI blindly:
    its due_text is kept only if it really looks like a time.

    Return (due_date, due_text). Examples:
      model says "dans 3 mois"  -> ("2025-08-25", "dans 3 mois")
      model says "null"         -> we look in the sentence instead
      model says "AU TOTAL :"   -> not a time: we look in the sentence instead
      nothing found anywhere    -> (None, None)"""

    # 1. Clean the AI's answer: the word "null" means nothing
    if model_due_text is not None:
        model_due_text = model_due_text.strip()
        if model_due_text.lower() in EMPTY_WORDS:
            model_due_text = None

    # 2. The AI's time words, if they really contain a time
    if model_due_text:
        due_date, found = read_due_date(model_due_text, discharge_date)
        if found:                                      # a date, "dans 3 mois", "à J10", "après 4 cycles"
            return due_date, model_due_text
        if VAGUE_TIME.search(model_due_text):          # "prochainement", "tous les 15 jours"
            return None, model_due_text

    # 3. Otherwise, look for a time in the source sentence
    due_date, found = read_due_date(source_sentence, discharge_date)
    if found:
        return due_date, found
    match = VAGUE_TIME.search(source_sentence)
    if match:
        return None, match.group(0)

    # 4. No time at all
    return None, None


# =====================================================================
# STEP 5. Put everything together for one report
# =====================================================================
def analyze(text, ai_model):
    """Read one report and build the dictionary that db.save_record() needs."""
    lines = split_sections(text)
    header = text[:1500]                     # the first lines: name, dates, department

    patient = read_patient(header)
    stay = read_stay(header, lines)
    stay["hospital_phone"] = read_phone(text)
    stay["doctor_name"], stay["other_doctors"] = read_doctors(text)
    stay["family_doctor"] = read_family_doctor(text)
    if stay["family_doctor"] in stay["other_doctors"]:                 # shown apart, not twice
        stay["other_doctors"].remove(stay["family_doctor"])
    medications = compare_medications(lines)

    # The AI model finds the tasks, our code checks them (see llm_extractor.py)
    accepted, rejected = ai_model.extract_tasks(text)

    tasks = []
    already_seen = []      # (type, date) of the tasks we already kept
    for task in accepted:
        # The CODE decides the time and computes the date, not the AI model.
        due_date, due_text = choose_due_date(task["due_text"], task["source_sentence"], stay["discharge_date"])

        # Some reports write the same action twice (two "Devenir" sections).
        # Same type + same date = same task: we keep only the first one.
        if due_date is not None:
            if (task["type"], due_date) in already_seen:
                continue
            already_seen.append((task["type"], due_date))

        tasks.append({
            "type": task["type"],
            "description": task["description"],
            "description_en": task.get("description_en") or task["description"],   # English, or French if missing
            "due_date": due_date,
            "due_text": due_text,
            "source_sentence": task["source_sentence"],
        })

    return {"patient": patient, "stay": stay, "medications": medications,
            "tasks": tasks, "rejected": rejected}


# =====================================================================
# Run on a folder
# =====================================================================
def find_reports(path, department=None):
    """Find the discharge reports: the files that end with "_CRH.txt".
    We look in the folder and in all its sub-folders.
    The other PARHAF documents (_CRO, _CRC, _ANAPATH...) are skipped."""
    if os.path.isfile(path):                 # the user gave one file, not a folder
        return [path]

    files = glob.glob(os.path.join(path, "**", "*_CRH.txt"), recursive=True)

    # Keep only one specialty, if asked (e.g. --department CARDIOLOGIE)
    if department:
        kept = []
        for f in files:
            folder_name = os.path.basename(os.path.dirname(f))
            if department.upper() in folder_name.upper():
                kept.append(f)
        files = kept

    return sorted(files)


def main():
    # 1. Read the options typed in the terminal
    parser = argparse.ArgumentParser(description="Read discharge reports and save them in the database.")
    parser.add_argument("path", help="one .txt file, or a folder like PARHAF/standalone")
    parser.add_argument("--department", help="only one specialty, e.g. CARDIOLOGIE")
    parser.add_argument("--limit", type=int, default=20, help="how many files (default 20, 0 = all)")
    args = parser.parse_args()

    # 2. Find the files
    files = find_reports(args.path, args.department)
    if args.limit > 0:
        files = files[:args.limit]           # keep only the first ones
    if len(files) == 0:
        print("No _CRH.txt file found. Check the path.")
        return
    print(len(files), "discharge report(s) found.")

    # 3. Get ready to talk to the AI model and open the database
    ai_model = LocalExtractor()
    print("Tasks found by the AI model " + ai_model.model + " (Ollama). It can take a while...")
    con = db.connect()
    kb = checks.load_knowledge_base()       # the rules written by people (knowledge_base.json)

    # 4. Read and save each report
    saved = 0
    for number, file_path in enumerate(files, start=1):
        file_name = os.path.basename(file_path)

        if db.already_imported(con, file_path):
            print(file_name + ": already in the database, skipped")
            continue

        with open(file_path, encoding="utf-8") as f:
            text = f.read()

        # Show that the program is working (the AI can take 1 to 3 minutes per report on a laptop)
        print(f"[{number}/{len(files)}] {file_name}: the AI is reading... (wait, don't press Ctrl+C)", flush=True)
        record = analyze(text, ai_model)
        patient_id, stay_id = db.save_record(con, record, file_path)
        saved = saved + 1

        # Show what we found
        print(file_name, "->", patient_id + ":", len(record["tasks"]), "tasks,",
              len(record["medications"]), "medications")
        for task in record["tasks"]:
            when = task["due_date"] or task["due_text"] or "no date"
            print("     [" + task["type"] + "]", task["description"], " (" + when + ")")
        for task in record["rejected"]:
            print("     REJECTED (sentence not in the report):", task.get("description"))
            print("              the model wrote:", task.get("source_sentence"))

        # 5. Check with the knowledge base: is a usual follow-up missing?
        for message in checks.check_new_report(con, stay_id, record, text, kb):
            print("     TO VERIFY BY A DOCTOR:", message)

    con.close()
    print()
    print(saved, "file(s) saved in", db.DB_PATH)


# This runs main() when you type "python extraction.py ..."
if __name__ == "__main__":
    main()
