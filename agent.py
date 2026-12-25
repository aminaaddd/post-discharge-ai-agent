"""
agent.py : the COORDINATOR AGENT. Run it once a day (like checks.py).

What it does, for each patient:
  1. The code gathers the FACTS (no AI): dates coming soon, tasks late, results not sent,
     messages from the patient, a doctor who did not answer...
  2. The AI model (Ollama, on your computer) reads these facts and CHOOSES ACTIONS
     from a CLOSED LIST, and explains why. It can't do anything else.
  3. The code CHECKS each action (allowed action? task of this patient? not done too recently?).
  4. The action is done:
       - a message to the PATIENT -> sent at once, with a sentence written by people
                                    (the AI never writes to the patient itself)
       - an action for the DOCTOR  -> waits for the doctor's click on his page (approve / ignore)
  5. Everything goes in the JOURNAL (table agent_actions), with the reason.

If the AI model is not available, simple backup RULES choose the actions (source = "rules").
The agent never gives medical advice and never changes anything medical by itself.

Run it:
  python agent.py                       (today)
  python agent.py --today 2025-06-22    (pretend we are on this day, for the demo)
"""

import argparse
import json
import os
import urllib.error
import urllib.request
from datetime import date

import db
import followup
from checks import french_date, load_knowledge_base

MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_URL = "http://localhost:11434/api/chat"

# The closed list of actions. "to" says who receives it.
ACTIONS = {
    "ask_patient_problem": "patient",   # "Don't forget...: if it is difficult, call the department."
    "ask_patient_result": "patient",    # "Have you done...? Remember to send the result."
    "alert_doctor": "doctor",           # a short note for the doctor (he clicks "Seen")
    "suggest_new_date": "doctor",       # the doctor chooses a new date (he clicks and gives the date)
}

# The sentences sent to the patient: written by PEOPLE, never by the AI
PATIENT_TEXTS = {
    "ask_patient_problem": "Bonjour {first_name}, n'oubliez pas : {task} ({when}). "
                           "Si c'est difficile, appelez le service (onglet Numéros).",
    "ask_patient_result": "Bonjour {first_name}, avez-vous fait : {task} ? Pensez à envoyer le résultat avec "
                          "le bouton « Ajouter le résultat ».",
}

SYSTEM_PROMPT = """You are a care COORDINATION assistant after a hospital stay. You are not a doctor.
You receive FACTS about one patient (JSON). Choose the useful actions, only from this list:
- ask_patient_problem: a date is coming soon or is passed and the task is not done -> ask the patient if they could book it.
- ask_patient_result: a test date is passed and no result was sent -> remind the patient to send the result.
- alert_doctor: the doctor must know something (the patient says they have a problem, a question without answer,
  a task late for many days...).
- suggest_new_date: the patient cannot do the task at the planned date -> the doctor may choose a new date.
Rules:
- Use only the facts. Never invent. Never give medical advice. Never interpret results or measures.
- Each action is about one task (task_id) when possible.
- reason: one short sentence in French, for the doctor, that says which facts led to the action.
- If nothing is needed, return an empty list."""

ANSWER_FORMAT = {
    "type": "object",
    "properties": {"actions": {"type": "array", "items": {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": list(ACTIONS)},
                       "task_id": {"type": ["integer", "null"]},
                       "reason": {"type": "string"}},
        "required": ["action", "task_id", "reason"]}}},
    "required": ["actions"],
}


# =====================================================================
# 1. The facts (no AI)
# =====================================================================
def gather_facts(con, patient_id, today, kb):
    """Everything the agent needs to know about one patient, as simple data."""
    record = db.get_patient_record(con, patient_id)
    today_date = date.fromisoformat(today)
    documents = db.list_documents(con, patient_id)
    chat = db.list_chat_messages(con, patient_id)

    tasks = []
    for task in record["tasks"]:
        if task["status"] in ("done", "cancelled") and followup.follow_kind(task, kb) != "result":
            continue
        kind = followup.follow_kind(task, kb)
        files = [d for d in documents if d["task_id"] == task["task_id"]]
        days_left = None
        if task["due_date"]:
            days_left = (date.fromisoformat(task["due_date"][:10]) - today_date).days
        tasks.append({
            "task_id": task["task_id"],
            "name": task["description"],
            "name_en": task.get("description_en") or task["description"],
            "kind": kind,                                       # action, result, weight, general...
            "status": task["status"],
            "due_date": task["due_date"],
            "days_left": days_left,                             # negative = date passed
            "waits_for_doctor": followup.needs_doctor(task, kind),
            "results_sent": len(files),
        })

    # Messages: what the patient wrote in the last days, and since when the doctor did not answer
    recent = [m for m in chat if m["sender"] == "patient"
              and (today_date - date.fromisoformat(m["sent_at"])).days <= 7]
    last_patient = max((m["sent_at"] for m in chat if m["sender"] == "patient"), default=None)
    last_doctor = max((m["sent_at"] for m in chat if m["sender"] == "doctor"), default=None)
    unanswered_days = None
    if last_patient and (last_doctor is None or last_doctor < last_patient):
        unanswered_days = (today_date - date.fromisoformat(last_patient)).days

    return {
        "patient": record["patient"]["first_name"] or "",
        "today": today,
        "tasks": tasks,
        "patient_messages_last_7_days": [{"date": m["sent_at"], "text": m["text"]} for m in recent],
        "days_since_patient_message_without_doctor_answer": unanswered_days,
    }


# =====================================================================
# 2a. The AI chooses the actions
# =====================================================================
def ask_model(facts):
    """Ask the local AI model. Return a list of actions, or None if the model can't be reached."""
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                     {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}],
        "format": ANSWER_FORMAT, "stream": False, "options": {"temperature": 0},
    }).encode("utf-8")
    request = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            answer = json.loads(response.read().decode("utf-8"))
        return json.loads(answer["message"]["content"]).get("actions", [])
    except (urllib.error.URLError, KeyError, ValueError, TimeoutError):
        return None


# =====================================================================
# 2b. The backup rules (if the AI is not available)
# =====================================================================
def rule_actions(facts, kb):
    """The same kind of decisions, with simple fixed rules."""
    settings = kb["agent"]
    actions = []
    problem_words = settings["problem_words"]
    complaint = next((m for m in facts["patient_messages_last_7_days"]
                      if any(w in m["text"].lower() for w in problem_words)), None)

    for task in facts["tasks"]:
        if task["waits_for_doctor"] or task["kind"] not in ("action", "result"):
            continue
        days_left = task["days_left"]
        not_done = task["status"] not in ("done", "cancelled")

        if task["kind"] == "result" and task["results_sent"]:
            continue                                   # a result was sent: the doctor will look at it
        if not_done and days_left is not None and 0 <= days_left <= settings["date_soon_days"]:
            actions.append({"action": "ask_patient_problem", "task_id": task["task_id"],
                            "reason": f"La date approche (dans {days_left} jour(s)) et la tâche n'est pas faite."})
        if not_done and days_left is not None and days_left < 0:
            actions.append({"action": "ask_patient_problem", "task_id": task["task_id"],
                            "reason": f"La date est passée depuis {-days_left} jour(s) et la tâche n'est pas faite."})
        if (task["kind"] == "result" and task["results_sent"] == 0 and days_left is not None
                and -days_left >= settings["result_missing_after_days"]):
            actions.append({"action": "ask_patient_result", "task_id": task["task_id"],
                            "reason": f"Examen prévu il y a {-days_left} jours, aucun résultat envoyé."})
        if complaint and not_done and days_left is not None:
            actions.append({"action": "suggest_new_date", "task_id": task["task_id"],
                            "reason": f"Le patient a écrit le {french_date(complaint['date'])} : « {complaint['text'][:120]} »"})
            complaint = None                       # one proposal for one complaint

    unanswered = facts["days_since_patient_message_without_doctor_answer"]
    if unanswered is not None and unanswered >= settings["doctor_silent_after_days"]:
        actions.append({"action": "alert_doctor", "task_id": None,
                        "reason": f"Message du patient sans réponse depuis {unanswered} jours."})
    return actions


# =====================================================================
# 3. Check and 4. do the actions
# =====================================================================
def check_action(action, facts):
    """Is this action allowed? Return the task (or None for a general action) if yes, or False if no."""
    if action.get("action") not in ACTIONS:
        return False
    task_id = action.get("task_id")
    if task_id is None:
        return None if ACTIONS[action["action"]] == "doctor" else False     # patient messages need a task
    for task in facts["tasks"]:
        if task["task_id"] == task_id:
            return task
    return False                                                            # not a task of this patient


def run_for_patient(con, patient_id, today, kb, use_ai=True):
    """Gather the facts, choose, check and do the actions for one patient. Return the done actions."""
    facts = gather_facts(con, patient_id, today, kb)
    actions, source = (ask_model(facts), "ai") if use_ai else (None, "rules")
    if actions is None:                                     # AI not available: backup rules
        actions, source = rule_actions(facts, kb), "rules"

    done = []
    for action in actions:
        result = do_action(con, patient_id, action, facts, today, kb, source)
        if result["accepted"]:
            done.append((result["to"], action["action"], result["task"], result["reason"], source))
    return done


def do_action(con, patient_id, action, facts, today, kb, source):
    """CHECK one action, then DO it. Used by this file AND by the MCP server (mcp_suivi.py):
    so the rules are the same, whoever chooses the action (rules, Ollama, or an OpenCode agent).
    Return {"accepted": True/False, "why": ..., "to": ..., "task": ..., "reason": ...}"""
    task = check_action(action, facts)
    if task is False:
        why = "action not in the closed list" if action.get("action") not in ACTIONS else "task is not a task of this patient"
        return {"accepted": False, "why": why}
    patient = db.get_patient_record(con, patient_id)["patient"]
    every = kb["agent"]["same_action_again_after_days"]
    period = date.fromisoformat(today).toordinal() // every       # same action at most once per period
    task_id = task["task_id"] if task else None
    key = f"{patient_id}-{action['action']}-{task_id}-{period}"
    to = ACTIONS[action["action"]]
    status = "sent" if to == "patient" else "proposed"
    reason = (action.get("reason") or "").strip()[:300]
    if not db.save_agent_action(con, patient_id, task_id, action["action"], reason, source, status, today, key):
        return {"accepted": False, "why": "same action already done recently"}
    if to == "patient":                                     # a sentence written by people, filled by the code
        when = french_date(task["due_date"]) if task and task["due_date"] else "date à préciser"
        text = PATIENT_TEXTS[action["action"]].format(first_name=patient["first_name"] or "",
                                                      task=task["name"], when=when)
        db.save_chat_message(con, patient_id, "assistant", text, today)
    return {"accepted": True, "why": "ok", "to": to, "task": task["name"] if task else "",
            "task_en": task["name_en"] if task else "", "reason": reason,
            "status": status}


def main():
    parser = argparse.ArgumentParser(description="The coordinator agent (run it once a day).")
    parser.add_argument("--today", help="pretend today is this date, e.g. 2025-06-22 (for the demo)")
    parser.add_argument("--rules", action="store_true", help="use only the backup rules (no AI)")
    args = parser.parse_args()
    today = args.today or date.today().isoformat()
    kb = load_knowledge_base()
    con = db.connect()
    print("Coordinator agent, day", french_date(today))
    total = 0
    for patient in db.list_patients(con):
        for to, action, task, reason, source in run_for_patient(con, patient["patient_id"], today, kb,
                                                                use_ai=not args.rules):
            total += 1
            who = "patient (sent)" if to == "patient" else "doctor (waits for his click)"
            print(f"  {patient['first_name']} {patient['last_name']} -> {action} [{task}] -> {who}")
            print(f"      why ({source}): {reason}")
    con.close()
    print(total, "action(s). Journal: table agent_actions.")


if __name__ == "__main__":
    main()