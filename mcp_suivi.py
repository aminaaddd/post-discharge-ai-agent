"""
mcp_suivi.py : the MCP server of OUR app ("suivi" = follow-up).

It gives an AI agent (in the Pi harness: .pi/mcp.json, or OpenCode: opencode.json) SAFE tools on the follow-up data.
The agent can READ the facts, and can PROPOSE an action. It can never do anything else:
  - the actions come from a CLOSED LIST (agent.ACTIONS)
  - every proposal is CHECKED BY THE CODE (agent.do_action): the same checks as agent.py
  - a message to the patient is ALWAYS a sentence written by people (agent.PATIENT_TEXTS)
  - an action for the doctor only WAITS for his click (approve / ignore) on his page
  - everything is written in the journal (table agent_actions), with source = "agent"
So the "intelligence" chooses, but the "rules" decide what is allowed. This is the harness.

The tools:
  patients   : who needs attention today (with simple counts, computed by the code)
  faits      : the facts of one patient (tasks, dates, results sent, messages) + allowed actions
  preuve     : the sentence of the discharge report a task comes from
  proposer   : propose ONE action (checked, then done or refused, with the reason)
  journal    : the last actions for this patient

Run it:  python mcp_suivi.py   (Pi or OpenCode start it by themselves)
The demo day can be set with SUIVI_TODAY=2025-06-22 (the demo reports are from 2025).
"""

import os
from datetime import date

try:
    from mcp.server.mcpserver import MCPServer          # mcp version 2
except ImportError:                                     # mcp version 1 (older name)
    from mcp.server.fastmcp import FastMCP as MCPServer

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # use OUR agent.py, from this folder
import agent
import db
from checks import load_knowledge_base

server = MCPServer(
    "suivi",
    instructions=("Tools of a post-hospital follow-up app. You are a care COORDINATION assistant, not a doctor. "
                  "Only use facts given by these tools. Never give medical advice, never interpret a result, "
                  "never change a treatment. You can only PROPOSE actions from the closed list; the code checks them."),
)

ACTION_HELP = {
    "ask_patient_problem": "patient: a date is soon or passed and the task is not done -> a reminder (sentence written by people)",
    "ask_patient_result": "patient: a test date is passed and no result was sent -> ask to send the result",
    "alert_doctor": "doctor: something the doctor must see (urgent message, task late for many days...)",
    "suggest_new_date": "doctor: the patient cannot do the task at the planned date -> the doctor chooses a new date",
}


def day(today):
    """The day to use: given by the agent, or SUIVI_TODAY (demo), or the real date."""
    value = (today or os.environ.get("SUIVI_TODAY") or date.today().isoformat())[:10]
    date.fromisoformat(value)                           # raises an error if it is not a date
    return value


@server.tool()
def patients() -> list:
    """The patients followed, with what needs attention (computed by the code, not by AI)."""
    today = day("")   # the real date (or SUIVI_TODAY for tests): the AI cannot choose it
    kb = load_knowledge_base()
    con = db.connect()
    result = []
    for p in db.list_patients(con):
        facts = agent.gather_facts(con, p["patient_id"], today, kb)
        late = [t for t in facts["tasks"] if t["days_left"] is not None and t["days_left"] < 0 and t["status"] != "done"]
        soon = [t for t in facts["tasks"] if t["days_left"] is not None and 0 <= t["days_left"] <= 2 and t["status"] != "done"]
        no_result = [t for t in facts["tasks"] if t["kind"] == "result" and t["days_left"] is not None
                     and t["days_left"] < 0 and t["results_sent"] == 0]
        urgent = [m for m in facts["patient_messages_last_7_days"] if "URGENT" in m["text"].upper()]
        result.append({"patient_id": p["patient_id"], "first_name": p["first_name"],
                       "late_tasks": len(late), "tasks_in_2_days": len(soon),
                       "results_missing": len(no_result), "urgent_messages": len(urgent)})
    con.close()
    if not result:          # say it clearly, so the model does not invent a patient
        return [{"message": "No patient in the database. Open the app once (python app.py, home page) "
                            "to create the demo patient. Do not invent any patient_id."}]
    return result


@server.tool()
def faits(patient_id: str) -> dict:
    """All the facts of one patient (no AI): tasks with dates and status, results sent, patient messages.
    Also the closed list of actions you may propose."""
    today = day("")   # the real date (or SUIVI_TODAY for tests): the AI cannot choose it
    con = db.connect()
    if db.get_patient_record(con, patient_id) is None:
        con.close()
        return {"error": "unknown patient: use only a patient_id given by the tool 'patients'"}
    facts = agent.gather_facts(con, patient_id, today, load_knowledge_base())
    con.close()
    facts["allowed_actions"] = ACTION_HELP
    return facts


@server.tool()
def preuve(task_id: int) -> dict:
    """The sentence of the discharge report this task comes from (the proof)."""
    con = db.connect()
    row = con.execute("SELECT description, source_sentence, due_text, due_date FROM tasks WHERE task_id = ?",
                      (task_id,)).fetchone()
    con.close()
    if row is None:
        return {"error": "unknown task"}
    return {"task": row["description"], "sentence_in_report": row["source_sentence"],
            "time_words": row["due_text"], "due_date": row["due_date"]}


@server.tool()
def proposer(patient_id: str, action: str, task_id: int = 0, raison: str = "") -> dict:
    """Propose ONE action from the closed list. The code checks it, then does it or refuses it.
    action: ask_patient_problem | ask_patient_result | alert_doctor | suggest_new_date
    task_id: the task concerned (0 = no task, only for alert_doctor)
    raison: one short sentence for the doctor: why (facts only)."""
    today = day("")   # the real date (or SUIVI_TODAY for tests): the AI cannot choose it
    kb = load_knowledge_base()
    con = db.connect()
    if db.get_patient_record(con, patient_id) is None:
        con.close()
        return {"accepted": False, "why": "unknown patient"}
    facts = agent.gather_facts(con, patient_id, today, kb)
    proposal = {"action": action, "task_id": task_id or None, "reason": raison}
    result = agent.do_action(con, patient_id, proposal, facts, today, kb, os.environ.get("SUIVI_SOURCE", "agent"))
    con.close()
    return result


@server.tool()
def journal(patient_id: str) -> list:
    """The last actions of the agent for this patient (to avoid asking the same thing again)."""
    con = db.connect()
    actions = db.list_agent_actions(con, patient_id)[:10]
    con.close()
    return [{"date": a["created_at"], "action": a["action"], "task_id": a["task_id"], "status": a["status"],
             "source": a["source"]} for a in actions]


if __name__ == "__main__":
    server.run()          # stdio: OpenCode starts this program and talks to it