# Emergency Hospital Resource & Bed Management System (EHRBMS)

A backend-first hospital triage, bed allocation, doctor scheduling, and clinical intake system built with **FastAPI**, **raw MySQL (embedded SQL, triggers, events, and ACID transactions — no ORM)**, a **multi-task fine-tuned DistilBERT NLU model**, and **local PDF/DOCX/OCR medical document extraction**.

## Architecture & Key Features

### 1. Relational Database & ACID Transactions (MySQL)
- **Normalized Schema:** Hospitals, wards, beds, doctors, patients, admissions, resources, inventory, pharmacy, and alert notifications (see [er_diagram.md](er_diagram.md) and [system_architecture.md](system_architecture.md)).
- **Database-Level Automation:**
  - `trg_after_admission_insert`: Automatically marks the assigned bed `Occupied` and doctor `Busy`.
  - `trg_after_discharge_update`: Automatically frees the bed and restores doctor availability upon discharge.
  - `trg_inventory_check`: Automatically raises low-stock notifications when inventory drops below threshold.
  - `clear_doctor_fatigue` (MySQL Event): Periodically resets doctor fatigue once `fatigued_until` expires.
- **ACID Transaction Demos ([task6_transactions_demo.py](task6_transactions_demo.py), [task6_queries.sql](task6_queries.sql)):** Demonstrates multi-table atomicity, concurrent bed double-booking rollback, inventory race-condition handling, and constraint enforcement.

### 2. Multi-Task DistilBERT NLU (`nlu/`)
- Custom PyTorch architecture (`ChatbotNLUModel` in [nlu/model.py](nlu/model.py)) with a shared **DistilBERT** encoder and **3 simultaneous heads** trained end-to-end:
  1. **Symptom classification**
  2. **Triage cluster classification**
  3. **Named Entity Recognition (NER)** for patient name, age, and phone number
- Includes synthetic training data generation ([nlu/synthetic_data.py](nlu/synthetic_data.py)), training ([nlu/train.py](nlu/train.py)), and CPU inference ([nlu/infer.py](nlu/infer.py)).

### 3. Diagnostic Triage Chatbot & Local Document OCR
- **Neurology Assistant Chatbot ([chatbot.py](chatbot.py)):** Kiosk-style structured intake, diagnostic triage, pharmacy recommendations, doctor reports, and automated emergency admission.
- **Local Document Extraction ([doc_extract.py](doc_extract.py)):** Extracts past medical history from uploaded PDFs, DOCX files, and scanned images locally using `PyMuPDF`, `python-docx`, and `EasyOCR` (no external vision API).

### 4. Backend API & Role-Based Access Control ([main.py](main.py))
- FastAPI REST API with **Admin** and **Doctor** roles, salted SHA-256 password hashing, and bearer token sessions.
- Enforces strict medical assignment constraints matching patient emergency level (`Critical`, `High`, `Medium`, `Low`) to valid doctor specializations and bed types.

---

## Tech Stack
- **Backend:** Python, FastAPI, Uvicorn
- **Database:** MySQL (`mysql-connector-python`, SQL triggers, scheduled events, ACID transactions)
- **ML / NLP / OCR:** PyTorch, HuggingFace Transformers (DistilBERT), PyMuPDF, python-docx, EasyOCR
- **Frontend:** Vanilla HTML/CSS/JavaScript dashboard served via FastAPI `StaticFiles`

---

## Quick Start

### 1. Initialize the MySQL Database
Import the schema dump (or run the individual SQL scripts):
```bash
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS emergency_hospital_db;"
mysql -u root -p emergency_hospital_db < database_dump.sql
```
*(Alternatively, run `init_db.sql`, `triggers.sql`, and `inventory_alerts.sql` in order.)*

### 2. Configure Environment Variables
Copy `.env.example` to `.env` and fill in your local MySQL credentials:
```env
DB_HOST=localhost
DB_USER=root
DB_PASSWORD=your_mysql_password_here
DB_NAME=emergency_hospital_db
```

### 3. Install Dependencies & Run
```bash
pip install -r requirements.txt
uvicorn main:app --reload
```
Open `http://localhost:8000` (interactive Swagger docs at `http://localhost:8000/docs`).

### 4. (Optional) Train the NLU Model or Run Transaction Demos
```bash
# Train the multi-task DistilBERT NLU checkpoint (writes to nlu/checkpoint/)
# If skipped, the chatbot automatically falls back to rule-based matching.
python -m nlu.train

# Run the SQL ACID transaction & concurrency demonstrations
python task6_transactions_demo.py
```

### Default Demo Credentials
- **Admin:** `admin1` / `admin1`
- **Doctor:** `drsharma201` / `doctor_201`

---

## Documentation
- [system_architecture.md](system_architecture.md) — System workflow, ER diagram, triggers, and triage matrix
- [er_diagram.md](er_diagram.md) — Entity-relationship schema
- [TASK6_README.md](TASK6_README.md) — Transaction demo & concurrency details
