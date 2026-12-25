"""
llm_extractor.py : ask a FREE AI model (on your own computer) to find the tasks in a report.

We use Ollama: a free program that runs AI models on your computer.
  - no API key, nothing to pay
  - the reports never leave your computer (good for health data)

How it works:
  1. We send the report to the model with clear instructions (SYSTEM_PROMPT).
  2. The model MUST answer with a fixed format (ANSWER_FORMAT): a list of tasks.
     So the answer is always clean data, never free text.
  3. Our code CHECKS each task the model gives:
     the sentence must really be in the report (at least 80% of its words in one line).
     If yes, we save the REAL line of the report, not the model's words.
     If not, the model invented it, and we reject the task.

The model never gives medical advice. It only lists what is written.

Before you run it (once):
  1. Install Ollama from ollama.com
  2. Download a model, in Git Bash:
         ollama pull qwen2.5:7b
     (smaller and faster, but less accurate: ollama pull qwen2.5:3b
      then: export OLLAMA_MODEL="qwen2.5:3b")
  3. Ollama must be running (it usually starts by itself after the install).

No Python library to install: we talk to Ollama with "urllib", which is part of Python.
"""

import json
import os
import re
import unicodedata
import urllib.error
import urllib.request


# ---------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------
# Which model to use. You can change it with: export OLLAMA_MODEL="qwen2.5:3b"
MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")

# The address of Ollama on your computer (this is the normal address)
OLLAMA_URL = "http://localhost:11434/api/chat"

# The 5 kinds of tasks we accept
TASK_TYPES = ["appointment", "test", "pending_result", "home_care", "monitoring"]


# ---------------------------------------------------------------------
# The instructions we give to the model
# ---------------------------------------------------------------------
SYSTEM_PROMPT = """You read French hospital discharge reports.
Your only job: list the follow-up ACTIONS that must happen AFTER the patient leaves the hospital.

Rules:
- Read the WHOLE report. Follow-up actions can be in several places: "Devenir", "Conclusion", "Au total",
  "Suites"... A report can even have TWO "Devenir" sections: read both.
- If the same action is written twice, return it only once.
- Only actions written in the document. Never add an action that is not written, even if it seems logical.
- Ignore what already happened during the stay (treatments given, exams done, "réalisé", "retrouvant").
- Ignore negations ("Pas de ...") and drugs taken only if needed ("si besoin", "sb").
- Medications and treatments are NOT tasks (they are handled elsewhere). Never return a task for:
  "Mise en place de traitements...", "Introduction de...", "Arrêt de...", "Poursuite du traitement",
  "Majoration de...". Only a CHECK of a treatment is a task (e.g. "Bilan hépatique à contrôler sous statine").
- If one sentence contains two actions (e.g. a consultation AND a blood test), return two tasks.
- type: appointment = rendez-vous/consultation/hospitalisation programmée/réadaptation (rééducation, centre de réadaptation),
  test = examen/bilan/prise de sang/imagerie,
  pending_result = résultat attendu, home_care = infirmier/kiné/pansement,
  monitoring = surveillance (poids, glycémie, tension...).
- source_sentence: copy the exact words from the document, character for character, no rewording.
- due_text: copy ONLY the time expression ("dans 3 semaines", "le 23/11/2026", "après 4 cycles", "prochainement").
  If the sentence says nothing about WHEN, due_text must be null (empty), not the word "null".
  Never put a section title ("AU TOTAL :") or a condition ("sous statine", "en cas de ...") in due_text.
- description: a SHORT French description in simple words a patient understands, 2 to 6 words.
  Do not copy the whole sentence.
- description_en: the SAME short description in simple English (e.g. "Liver blood test").

Examples:
  "Bilan hépatique à contrôler dans un mois"
     -> type test, description "Bilan hépatique", description_en "Liver blood test", due_text "dans un mois"
  "Hospitalisation de semaine dans 15 jours pour explorer son atteinte coronaire"
     -> type appointment, description "Hospitalisation de semaine (bilan coronaire)",
        description_en "Short hospital stay (heart check-up)", due_text "dans 15 jours"
  "Mise en place de traitements cardioprotecteurs"
     -> NOT a task (it is a treatment)
  "Pas de GCSF"
     -> NOT a task (negation)
- If there is no follow-up action, return an empty list.
- You never give medical advice, never interpret results, never change a treatment."""


# ---------------------------------------------------------------------
# The answer format the model must use
# ---------------------------------------------------------------------
# It says: answer with a list called "tasks".
# Each task has 5 fields: type, description (French), description_en (English), due_text, source_sentence.
ANSWER_FORMAT = {
    "type": "object",
    "properties": {
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": TASK_TYPES},   # only one of our 5 types
                    "description": {"type": "string"},
                    "description_en": {"type": "string"},
                    "due_text": {"type": ["string", "null"]},          # text, or nothing
                    "source_sentence": {"type": "string"},
                },
                "required": ["type", "description", "description_en", "due_text", "source_sentence"],
            },
        }
    },
    "required": ["tasks"],
}


# A task is accepted if at least 80% of the words of its sentence are in ONE line of the report
MIN_WORDS_FOUND = 0.8


def simplify(text):
    """Put text in lowercase and replace all spaces and line breaks by one space.
    This way, we can compare two texts even if the line breaks are different."""
    text = re.sub(r"\s+", " ", text)      # many spaces / line breaks -> one space
    return text.strip().lower()


def words_of(text):
    """The words of a text, without accents, in lowercase, only words of 3 letters or more.
    "Bilan hépatique à contrôler" -> {"bilan", "hepatique", "controler"}"""
    text = unicodedata.normalize("NFD", text.lower())                 # "é" -> "e" + accent
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")  # remove the accents
    words = re.findall(r"[a-z0-9]+", text)
    result = set()
    for word in words:
        if len(word) >= 3:                      # skip small words like "a", "de", "le"
            result.add(word)
    return result


def find_real_sentence(model_sentence, report_text):
    """The model does not always copy the sentence exactly. So we look for the line
    of the report that looks the most like the model's sentence.

    Return the REAL line of the report, or None if no line is close enough
    (then the model probably invented the task)."""
    if model_sentence.strip() == "":
        return None

    # 1. Easy case: the sentence is exactly in the report
    if simplify(model_sentence) in simplify(report_text):
        return model_sentence

    # 2. Otherwise: for each line, count how many words of the sentence are in it
    sentence_words = words_of(model_sentence)
    if len(sentence_words) == 0:
        return None

    best_line = None
    best_score = 0
    for line in report_text.splitlines():
        line = line.strip(" -•*\t")
        if line == "":
            continue
        common_words = sentence_words & words_of(line)          # words in both
        score = len(common_words) / len(sentence_words)         # 0.0 to 1.0
        if score > best_score:
            best_score = score
            best_line = line

    if best_score >= MIN_WORDS_FOUND:
        return best_line
    return None


class LocalExtractor:
    """Talks to the AI model on your computer (through Ollama)."""

    def __init__(self):
        self.model = MODEL

    def ask_model(self, report_text):
        """Send the report to the model and get back its list of tasks."""

        # 1. The message we send to Ollama
        request_data = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": "Discharge report:\n\n" + report_text},
            ],
            "format": ANSWER_FORMAT,          # the model MUST answer with this format
            "stream": False,                  # we want the whole answer at once
            "options": {"temperature": 0},    # 0 = no creativity, always the same answer
        }
        body = json.dumps(request_data).encode("utf-8")
        request = urllib.request.Request(OLLAMA_URL, data=body,
                                         headers={"Content-Type": "application/json"})

        # 2. Send it and wait for the answer (it can take a while on a laptop)
        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                answer = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            # Ollama answered with an error, for example: the model is not downloaded
            raise SystemExit("Ollama error: " + error.read().decode("utf-8", "ignore") +
                             "\nDid you download the model?  ollama pull " + self.model)
        except urllib.error.URLError:
            # We could not reach Ollama at all
            raise SystemExit("Can't reach Ollama. Is it installed and running? "
                             "Open the Ollama app, or type: ollama serve")

        # 3. The model's answer is a JSON text inside answer["message"]["content"]
        try:
            content = json.loads(answer["message"]["content"])
        except (KeyError, json.JSONDecodeError):
            print("     Warning: the model's answer was not valid, this report gets no tasks.")
            return []
        return content.get("tasks", [])

    def extract_tasks(self, report_text):
        """Ask the model, then check each task.
        Return two lists: the accepted tasks and the rejected tasks."""
        accepted = []
        rejected = []

        for task in self.ask_model(report_text):
            sentence = task.get("source_sentence") or ""

            # Check 1: the sentence is really in the report (exactly, or almost)
            real_sentence = find_real_sentence(sentence, report_text)
            # Check 2: the type is one of our 5 types
            type_is_ok = task.get("type") in TASK_TYPES

            if real_sentence is not None and type_is_ok:
                task["source_sentence"] = real_sentence   # we keep the REAL words of the report
                accepted.append(task)
            else:
                rejected.append(task)               # invented, or a mistake

        return accepted, rejected
