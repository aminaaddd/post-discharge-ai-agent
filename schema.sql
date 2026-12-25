-- =====================================================================
-- schema.sql : the plan of our database
-- =====================================================================
-- A database is like an Excel file with several sheets.
-- Each "TABLE" below is one sheet:
--   - the columns are fixed (name, date...)
--   - each row is one thing (one patient, one task...)
--
-- This file does NOT contain data. It only says which tables and
-- columns to create. db.py reads this file to build the database.
--
-- "IF NOT EXISTS" means: create the table only if it is not there yet.
-- =====================================================================


-- ---------------------------------------------------------------------
-- Table 1: patients  (one row = one patient)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS patients (
  patient_id  TEXT PRIMARY KEY,   -- unique code for the patient, e.g. PAT-7F3K-92QD
                                  -- (PRIMARY KEY = two patients can never have the same code)
  last_name   TEXT,               -- family name, e.g. Wolicki
  first_name  TEXT,               -- first name, e.g. Valerianne
  sex         TEXT,               -- F or M
  phone       TEXT,               -- phone number for the reminders (typed by the hospital)
  ask_weight  INTEGER DEFAULT 0,  -- 1 = the doctor asks the patient to weigh himself every day
  ask_bp      INTEGER DEFAULT 0,  -- 1 = the doctor asks the patient to take his blood pressure every day
  contact_name  TEXT,             -- a close person to warn in an emergency (written by the patient)
  contact_phone TEXT
);


-- ---------------------------------------------------------------------
-- Table 2: stays  (one row = one hospital stay)
-- A patient can come to the hospital several times,
-- so one patient can have several stays.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stays (
  stay_id         INTEGER PRIMARY KEY AUTOINCREMENT,  -- number 1, 2, 3... given automatically
  patient_id      TEXT NOT NULL REFERENCES patients(patient_id),
                                  -- which patient this stay belongs to
                                  -- (REFERENCES = this code must exist in the patients table)
  department      TEXT,           -- hospital department, e.g. Cardiologie
  discharge_date  TEXT,           -- the day the patient went home, e.g. 2025-03-07
  reason          TEXT,           -- why the patient came to the hospital
  hospital_phone  TEXT,           -- phone number of the department, COPIED from the report (never searched by the AI)
  doctor_name     TEXT,           -- the doctor who signed the report, e.g. "Dr Flavien Stocker" (the patient's contact)
  other_doctors   TEXT,           -- JSON list of the other doctors named in the report, e.g. ["Dr BENICHOU"]
  family_doctor   TEXT,           -- the family doctor (médecin traitant) if the report names him, e.g. "Dr Paul Modèle"
  source_file     TEXT            -- name of the report file we read
);


-- ---------------------------------------------------------------------
-- Table 3: medications  (one row = one medicine)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS medications (
  medication_id  INTEGER PRIMARY KEY AUTOINCREMENT,   -- number given automatically
  stay_id        INTEGER NOT NULL REFERENCES stays(stay_id),
                                  -- which stay this medicine comes from
  name           TEXT,            -- e.g. Bisoprolol
  dosage         TEXT,            -- e.g. 2,5 mg matin et soir
  category       TEXT             -- usual     = same as before the stay
                                  -- modified  = same medicine, new dose
                                  -- new       = started at the hospital
                                  -- as_needed = only if needed ("si besoin")
                                  -- stopped   = stopped
                                  -- discharge = given at discharge (we can't compare)
);


-- ---------------------------------------------------------------------
-- Table 4: tasks  (one row = one thing to do after the hospital)
-- This is the most important table for the patient app.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tasks (
  task_id          INTEGER PRIMARY KEY AUTOINCREMENT, -- number given automatically
  stay_id          INTEGER NOT NULL REFERENCES stays(stay_id),
                                  -- which stay this task comes from
  type             TEXT,          -- appointment    = rendez-vous
                                  -- test           = examen, prise de sang, scanner...
                                  -- pending_result = a result we are waiting for
                                  -- home_care      = nurse, physio at home
                                  -- monitoring     = check weight, blood sugar...
  description      TEXT,          -- what to do, in short, in French
  description_en   TEXT,          -- the same, in English (written by the AI, for the patient app)
  due_date         TEXT,          -- the date computed by the code, e.g. 2025-04-07
  due_text         TEXT,          -- the words from the report, e.g. "dans 3 semaines"
  status           TEXT DEFAULT 'todo',
                                  -- todo = to do, scheduled = appointment taken,
                                  -- done = done, cancelled = cancelled
                                  -- (DEFAULT 'todo' = every new task starts as "todo")
  source_sentence  TEXT,          -- the exact sentence from the report (to check nothing is invented)
  frequency        TEXT,          -- set by the doctor: once, daily, weekly, monthly
  instructions     TEXT,          -- set by the doctor: what to do, in simple words
  confirmed_at     TEXT           -- the day the doctor validated "what and when" (empty = not yet)
);


-- ---------------------------------------------------------------------
-- Table 5: notifications  (one row = one message made by checks.py)
-- Reminders for the patient, alerts for the doctor or the hospital,
-- and "to verify" messages from the knowledge base.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS notifications (
  notification_id  INTEGER PRIMARY KEY AUTOINCREMENT, -- number given automatically
  stay_id          INTEGER NOT NULL REFERENCES stays(stay_id),
  task_id          INTEGER REFERENCES tasks(task_id), -- empty if the message is not about one task
  kind             TEXT,          -- reminder         = reminder before the date (to the patient)
                                  -- ask_patient      = question about a task without date (to the patient)
                                  -- late             = the task is late (to the doctor or hospital)
                                  -- missing_followup = the knowledge base found a possible missing task
  recipient        TEXT,          -- patient, family_doctor or hospital
  message          TEXT,          -- the text of the message
  check_key        TEXT UNIQUE,   -- a code for this exact message: the same message is never made twice
                                  -- (UNIQUE = two rows can never have the same code)
  created_at       TEXT           -- the day the message was made
);


-- ---------------------------------------------------------------------
-- Table 6: daily_checks  (one row = one daily check filled by the patient)
-- The patient app has a small form: how I feel, weight, blood pressure.
-- The app only SAVES these answers. It never interprets them.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS daily_checks (
  check_id     INTEGER PRIMARY KEY AUTOINCREMENT,   -- number given automatically
  patient_id   TEXT NOT NULL REFERENCES patients(patient_id),
  day          TEXT,              -- the day of the check, e.g. 2025-06-02
  feeling      TEXT,              -- bien, moyen or mal
  weight_kg    REAL,              -- weight in kg (can be empty)
  systolic     INTEGER,           -- blood pressure, high number, e.g. 13 or 130 (can be empty)
  diastolic    INTEGER,           -- blood pressure, low number, e.g. 8 or 80 (can be empty)
  note         TEXT               -- anything the patient wants to say
);


-- ---------------------------------------------------------------------
-- Table 7: measures  (one row = one measure typed by the patient)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS measures (
  measure_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id   TEXT NOT NULL REFERENCES patients(patient_id),
  day          TEXT,              -- e.g. 2025-06-05
  kind         TEXT,              -- weight or blood_pressure
  value        REAL,              -- weight in kg, or the top number of the blood pressure
  value2       REAL               -- the bottom number of the blood pressure (empty for weight)
);


-- ---------------------------------------------------------------------
-- Table 8: chat_messages  (one row = one message between the patient and the doctor)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_messages (
  message_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id   TEXT NOT NULL REFERENCES patients(patient_id),
  sender       TEXT,              -- patient or doctor
  text         TEXT,
  sent_at      TEXT               -- e.g. 2025-06-05
);


-- ---------------------------------------------------------------------
-- Table 9: documents  (one row = one result file sent for a task)
-- e.g. the radiology report (PDF), a photo, or MRI / X-ray images (DICOM)
-- The app never interprets these files: it only makes sure the doctor sees them.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
  document_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id        INTEGER NOT NULL REFERENCES tasks(task_id),
  patient_id     TEXT NOT NULL REFERENCES patients(patient_id),
  stored_name    TEXT,            -- random file name in the uploads folder (never the patient's name)
  original_name  TEXT,            -- the name of the file on the patient's phone, only to show it
  kind           TEXT,            -- pdf, image or dicom
  preview_name   TEXT,            -- for DICOM: a PNG picture made from the image (can be empty)
  uploaded_at    TEXT,            -- e.g. 2025-06-25
  read_at        TEXT             -- the day the doctor pressed "Read" (empty = not read yet)
);


-- ---------------------------------------------------------------------
-- Table 10: agent_actions  (one row = one action chosen by the coordinator agent: the journal)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agent_actions (
  action_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id   TEXT NOT NULL REFERENCES patients(patient_id),
  task_id      INTEGER REFERENCES tasks(task_id),
  action       TEXT,              -- ask_patient_problem, ask_patient_result, alert_doctor, suggest_new_date
  reason       TEXT,              -- why the agent chose it (shown to the doctor)
  source       TEXT,              -- "ai" (chosen by the AI model) or "rules" (backup rules)
  status       TEXT,              -- sent (message to the patient), proposed (waits for the doctor), approved, ignored
  created_at   TEXT,
  decided_at   TEXT,
  action_key   TEXT UNIQUE        -- avoids doing the same action again too soon
);
