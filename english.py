"""
english.py : translate a few French words of the report into English, for the patient app.

Why not use the AI here?
  Doses are important for safety. A word list always gives the same result and can never
  change a number. So "2,5 mg matin et soir" becomes "2.5 mg morning and evening",
  and the numbers stay exactly the same.

Words that are not in the lists simply stay as they are.
To add a word, add a line to the right list below.
"""

import re

# ---------------------------------------------------------------------
# 1. Doses and how to take a medicine
# Longer phrases come FIRST, so "matin et soir" is translated before "matin".
# ---------------------------------------------------------------------
DOSAGE_WORDS = [
    (r"\(nouveau\)", "(new)"),
    (r"\(modifié\)", "(changed)"),
    (r"matin, midi et soir", "morning, noon and evening"),
    (r"matin et soir", "morning and evening"),
    (r"matin et midi", "morning and noon"),
    (r"midi et soir", "noon and evening"),
    (r"le matin", "in the morning"),
    (r"le midi", "at noon"),
    (r"le soir", "in the evening"),
    (r"au coucher", "at bedtime"),
    (r"au r[ée]veil", "when you wake up"),
    (r"[àa] chaque repas", "with each meal"),
    (r"pendant les repas", "with meals"),
    (r"si besoin", "if needed"),
    (r"\bsb\b", "if needed"),
    (r"si douleurs?", "if pain"),
    (r"par jour", "per day"),
    (r"/j\b", " per day"),
    (r"toutes les (\d+) ?heures", r"every \1 hours"),
    (r"[àa] porter de (\d+) ?h ?[àa] (\d+) ?h", r"to wear from \1:00 to \2:00"),
    (r"injections? sous-cutan[ée]es?", "injection under the skin"),
    (r"jusqu'au", "until"),
    (r"jusqu'[àa]", "up to"),
    (r"pendant", "for"),
    (r"inclus", "included"),
    (r"comprim[ée]s", "tablets"),
    (r"comprim[ée]", "tablet"),
    (r"\bcp\b", "tablet"),
    (r"g[ée]lules", "capsules"),
    (r"g[ée]lule", "capsule"),
    (r"sachets", "sachets"),
    (r"bouff[ée]es", "puffs"),
    (r"bouff[ée]e", "puff"),
    (r"unit[ée]s", "units"),
    (r"\b1 fois\b", "once"),
    (r"\b2 fois\b", "twice"),
    (r"\bfois\b", "times"),
    (r"\bjours\b", "days"),
    (r"\bjour\b", "day"),
    (r"\bsemaines?\b", "weeks"),
    (r"\bmois\b", "months"),
    (r"\bmatin\b", "morning"),
    (r"\bmidi\b", "noon"),
    (r"\bsoir\b", "evening"),
    (r"\bpuis\b", "then"),
    (r"\bet\b", "and"),
]


def translate_dosage(text):
    """"100 mg le soir" -> "100 mg in the evening" ; "2,5 mg" -> "2.5 mg" """
    if not text:
        return text
    text = re.sub(r"(\d),(\d)", r"\1.\2", text)        # French comma in numbers -> point
    for french, english in DOSAGE_WORDS:
        text = re.sub(french, english, text, flags=re.I)
    return text


def translate_medicine_name(name):
    """Only the French words AROUND the medicine name: "Patch de trinitrine" -> "trinitrine patch".
    The medicine name itself is never changed."""
    if not name:
        return name
    name = re.sub(r"^patch de (.+)$", r"\1 patch", name, flags=re.I)
    name = re.sub(r"^collyre (.+)$", r"\1 eye drops", name, flags=re.I)
    name = re.sub(r"^sirop (.+)$", r"\1 syrup", name, flags=re.I)
    return name


# ---------------------------------------------------------------------
# 2. Times without an exact date ("prochainement", "hebdomadaire"...)
# ---------------------------------------------------------------------
TIME_WORDS = [
    (r"^prochainement$", "soon"),
    (r"^rapidement$", "soon"),
    (r"^bient[ôo]t$", "soon"),
    (r"^d[èe]s que possible$", "as soon as possible"),
    (r"^r[ée]guli[èe]rement$", "regularly"),
    (r"^quotidiennement$", "every day"),
    (r"^hebdomadaire(ment)?$", "every week"),
    (r"^mensuel(le)?(ment)?$", "every month"),
    (r"^bimensuel(le)?(ment)? pour les premiers mois$", "twice a month for the first months"),
    (r"^bimensuel(le)?(ment)?$", "twice a month"),
    (r"^trimestriel(le)?(ment)?$", "every 3 months"),
    (r"^annuel(le)?(ment)?$", "every year"),
    (r"^tous les (\d+) jours$", r"every \1 days"),
    (r"^(tous les jours|chaque jour)$", "every day"),
    (r"^(tous les matins|chaque matin)$", "every morning"),
    (r"^(tous les soirs|chaque soir)$", "every evening"),
    (r"^toutes les (\d+) semaines$", r"every \1 weeks"),
    (r"^apr[èe]s (\d+) cycles?$", r"after \1 cycles"),
    (r"^avant la prochaine cure$", "before the next treatment"),
]


def translate_time(text):
    """Translate a time without a date. Return None if we don't know the words
    (then the app shows "No exact date" instead of French words)."""
    if not text:
        return None
    clean = text.strip().lower()
    for french, english in TIME_WORDS:
        if re.search(french, clean):
            return re.sub(french, english, clean)
    return None


# ---------------------------------------------------------------------
# 3. Hospital departments
# ---------------------------------------------------------------------
DEPARTMENTS = {
    "cardiologie": "Cardiology",
    "pneumologie": "Respiratory medicine",
    "cancérologie": "Oncology",
    "oncologie": "Oncology",
    "neurologie": "Neurology",
    "gastro-entérologie": "Gastroenterology",
    "néphrologie": "Nephrology",
    "endocrinologie": "Endocrinology",
    "gériatrie": "Geriatrics",
    "médecine interne": "Internal medicine",
    "chirurgie": "Surgery",
    "orthopédie": "Orthopaedics",
    "urologie": "Urology",
    "gynécologie": "Gynaecology",
    "pédiatrie": "Paediatrics",
    "psychiatrie": "Psychiatry",
    "rhumatologie": "Rheumatology",
    "dermatologie": "Dermatology",
    "hématologie": "Haematology",
    "infectiologie": "Infectious diseases",
}


def translate_department(name):
    """"CARDIOLOGIE" -> "Cardiology". Unknown names stay as they are."""
    if not name:
        return name
    return DEPARTMENTS.get(name.strip().lower(), name)