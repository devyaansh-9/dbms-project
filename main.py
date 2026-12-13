"""
Emergency Hospital Management System - Backend
Task 5: FastAPI + Embedded SQL (no ORM)
Database: emergency_hospital_db (MySQL)
"""

from fastapi import FastAPI, HTTPException, Depends, Header, UploadFile, File, Form
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional
import mysql.connector
from mysql.connector import errors as mysql_errors
import os
import hashlib
import secrets
import json
import re
import uuid
import chatbot as cb
import doc_extract
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ─────────────────────────────────────────────
# App Initialization
# ─────────────────────────────────────────────
app = FastAPI(title="Emergency Hospital Management System", version="1.0.0")

# In-memory session store: token -> username
sessions: dict = {}

# ─────────────────────────────────────────────
# Database Configuration
# ─────────────────────────────────────────────
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", ""),
    "database": os.getenv("DB_NAME", "emergency_hospital_db"),
    "autocommit": True
}

def get_db():
    """Create and return a new DB connection."""
    return mysql.connector.connect(**DB_CONFIG)


# ─────────────────────────────────────────────
# Patient document uploads (past medical history attachments)
# ─────────────────────────────────────────────
UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads", "medical_docs")
os.makedirs(UPLOAD_DIR, exist_ok=True)
ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx"}
MAX_UPLOAD_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB

# ─────────────────────────────────────────────
# Urgency -> allowed specialization/bed-type mappings, shared by the manual
# /api/admissions endpoint and the chatbot's automatic admission logic.
# ─────────────────────────────────────────────
ALLOWED_DOCTORS = {
    "Critical": ["ICU", "Emergency", "Surgery", "Cardiology", "Neurology"],
    "High": ["Emergency", "Surgery", "Orthopedics", "Cardiology", "Neurology"],
    "Medium": ["General", "Orthopedics", "Pediatrics", "ENT"],
    "Low": ["General", "Dermatology", "ENT", "Pediatrics"]
}

ALLOWED_BEDS = {
    "Critical": ["ICU"],
    "High": ["Emergency", "ICU"],
    "Medium": ["General", "Emergency"],
    "Low": ["General"]
}


# ─────────────────────────────────────────────
# Password Hashing (SHA-256 + salt)
# ─────────────────────────────────────────────
def hash_password(password: str) -> str:
    """Hash a password with a random salt using SHA-256."""
    salt = secrets.token_hex(16)
    hashed = hashlib.sha256((salt + password).encode()).hexdigest()
    return f"{salt}:{hashed}"

def verify_password(password: str, stored: str) -> bool:
    """Verify a plaintext password against a stored salt:hash."""
    parts = stored.split(":")
    if len(parts) != 2:
        return False
    salt, hashed = parts
    return hashlib.sha256((salt + password).encode()).hexdigest() == hashed


# ─────────────────────────────────────────────
# Startup: Create users table & default admin
# ─────────────────────────────────────────────
@app.on_event("startup")
def startup():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            username VARCHAR(50) PRIMARY KEY,
            password_hash VARCHAR(200) NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN role ENUM('Admin', 'Doctor') DEFAULT 'Admin'")
    except Exception:
        pass
        
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN doctor_id INT DEFAULT NULL")
    except Exception:
        pass
    conn.commit()
    # Create 10 default admin accounts if they don't exist
    for i in range(1, 11):
        username = f"admin{i}"
        cursor.execute("SELECT COUNT(*) FROM users WHERE username = %s", (username,))
        if cursor.fetchone()[0] == 0:
            ph = hash_password(username)
            cursor.execute(
                "INSERT INTO users (username, password_hash, role) VALUES (%s, %s, 'Admin')",
                (username, ph)
            )
            
    # Doctor users
    cursor.execute("SELECT doctor_id, name FROM doctor")
    for doc in cursor.fetchall():
        doc_id = doc[0]
        name_clean = str(doc[1]).replace('Dr. ', '').replace(' ', '').lower()
        username = f"dr{name_clean}{doc_id}"
        password = f"doctor_{doc_id}"
        
        cursor.execute("SELECT COUNT(*) FROM users WHERE username = %s", (username,))
        if cursor.fetchone()[0] == 0:
            ph = hash_password(password)
            cursor.execute(
                "INSERT INTO users (username, password_hash, role, doctor_id) VALUES (%s, %s, %s, %s)",
                (username, ph, 'Doctor', doc_id)
            )
            
    # --- DOCTOR FATIGUE ENGINE AUTOMATED SETUP ---
    # 1. Schema Updates
    cursor.execute("ALTER TABLE doctor MODIFY COLUMN availability_status ENUM('Available','Busy','On Leave','Fatigued') DEFAULT 'Available'")
    try:
        cursor.execute("ALTER TABLE doctor ADD COLUMN fatigued_until DATETIME DEFAULT NULL")
    except Exception as e:
        if "Duplicate column name" not in str(e): print("Warning adding fatigued_until:", e)
    cursor.execute("ALTER TABLE admission MODIFY COLUMN admission_date DATETIME NOT NULL")
    
    # 2. Trigger Logic
    # (doctor_fatigue_check trigger removed - moved to python API layer to avoid mutating table errors)
    
    # 4. INVENTORY AUTO-ALERT SETUP
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS notification (
            notification_id INT AUTO_INCREMENT PRIMARY KEY,
            message VARCHAR(255) NOT NULL,
            type ENUM('Info', 'Warning', 'Critical') DEFAULT 'Warning',
            is_read BOOLEAN DEFAULT FALSE,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("DROP TRIGGER IF EXISTS trg_inventory_check")
    cursor.execute("""
        CREATE TRIGGER trg_inventory_check
        AFTER UPDATE ON inventory
        FOR EACH ROW
        BEGIN
            IF NEW.quantity <= NEW.threshold_level AND OLD.quantity > NEW.threshold_level THEN
                INSERT INTO notification (message, type)
                VALUES (
                    CONCAT('Low Stock Alert: "', 
                           (SELECT resource_name FROM resource WHERE resource_id = NEW.resource_id), 
                           '" is at ', NEW.quantity, ' (Threshold: ', NEW.threshold_level, ')'),
                    'Critical'
                );
            END IF;
        END
    """)
    conn.commit()
    # 3. Scheduled Event (Cooldown Cleanup)
    try:
        cursor.execute("SET GLOBAL event_scheduler = ON")
    except Exception as e:
        pass # May fail if not SUPER user

    cursor.execute("DROP EVENT IF EXISTS clear_doctor_fatigue")
    cursor.execute("""
        CREATE EVENT clear_doctor_fatigue
        ON SCHEDULE EVERY 1 MINUTE
        DO
            UPDATE doctor
            SET availability_status = 'Available',
                fatigued_until = NULL
            WHERE availability_status = 'Fatigued'
              AND fatigued_until <= NOW()
    """)
    conn.commit()

    # --- NEUROLOGY ASSISTANT CHATBOT: schema setup ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS chatbot_session (
            session_id VARCHAR(64) PRIMARY KEY,
            language VARCHAR(5) DEFAULT 'en',
            state VARCHAR(30) DEFAULT 'greeting',
            context_enc TEXT,
            status ENUM('In Progress','Completed') DEFAULT 'In Progress',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS chatbot_message (
            message_id INT AUTO_INCREMENT PRIMARY KEY,
            session_id VARCHAR(64) NOT NULL,
            sender ENUM('user','bot') NOT NULL,
            message_enc TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (session_id) REFERENCES chatbot_session(session_id) ON DELETE CASCADE
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS symptom_report (
            report_id INT AUTO_INCREMENT PRIMARY KEY,
            session_id VARCHAR(64) NOT NULL,
            patient_name_enc TEXT,
            age INT DEFAULT NULL,
            gender VARCHAR(20) DEFAULT NULL,
            phone_enc TEXT,
            symptoms_enc TEXT,
            history_enc TEXT,
            medications_enc TEXT,
            concerns_enc TEXT,
            urgency VARCHAR(20) DEFAULT 'Low',
            language VARCHAR(5) DEFAULT 'en',
            status ENUM('Pending Review','Reviewed') DEFAULT 'Pending Review',
            reviewed_by VARCHAR(50) DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (session_id) REFERENCES chatbot_session(session_id) ON DELETE CASCADE
        )
    """)
    # Migration for databases created before phone capture was added.
    # (MySQL, unlike MariaDB, has no "ADD COLUMN IF NOT EXISTS" -- check first.)
    cursor.execute("""
        SELECT COUNT(*) FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = 'symptom_report' AND column_name = 'phone_enc'
    """)
    if cursor.fetchone()[0] == 0:
        cursor.execute("ALTER TABLE symptom_report ADD COLUMN phone_enc TEXT")
    cursor.execute("""
        SELECT COUNT(*) FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = 'symptom_report' AND column_name = 'linked_patient_id'
    """)
    if cursor.fetchone()[0] == 0:
        cursor.execute("ALTER TABLE symptom_report ADD COLUMN linked_patient_id INT DEFAULT NULL")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS medicine (
            medicine_id INT AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(150) NOT NULL UNIQUE,
            category VARCHAR(80) DEFAULT NULL,
            dosage_form VARCHAR(40) DEFAULT NULL
        )
    """)
    cursor.execute("SELECT COUNT(*) FROM medicine")
    if cursor.fetchone()[0] == 0:
        seed_medicines = [
            ("Paracetamol", "Analgesic/Antipyretic", "Tablet"),
            ("Ibuprofen", "NSAID", "Tablet"),
            ("Aspirin", "NSAID", "Tablet"),
            ("Amoxicillin", "Antibiotic", "Capsule"),
            ("Azithromycin", "Antibiotic", "Tablet"),
            ("Ceftriaxone", "Antibiotic", "Injection"),
            ("Metronidazole", "Antibiotic", "Tablet"),
            ("Omeprazole", "PPI", "Capsule"),
            ("Pantoprazole", "PPI", "Tablet"),
            ("Ondansetron", "Antiemetic", "Tablet"),
            ("Domperidone", "Antiemetic", "Tablet"),
            ("Metformin", "Antidiabetic", "Tablet"),
            ("Insulin", "Antidiabetic", "Injection"),
            ("Amlodipine", "Antihypertensive", "Tablet"),
            ("Losartan", "Antihypertensive", "Tablet"),
            ("Atorvastatin", "Statin", "Tablet"),
            ("Clopidogrel", "Antiplatelet", "Tablet"),
            ("Warfarin", "Anticoagulant", "Tablet"),
            ("Furosemide", "Diuretic", "Tablet"),
            ("Levetiracetam", "Anticonvulsant", "Tablet"),
            ("Sodium Valproate", "Anticonvulsant", "Tablet"),
            ("Carbamazepine", "Anticonvulsant", "Tablet"),
            ("Phenytoin", "Anticonvulsant", "Tablet"),
            ("Gabapentin", "Neuropathic Pain", "Capsule"),
            ("Pregabalin", "Neuropathic Pain", "Capsule"),
            ("Sumatriptan", "Antimigraine", "Tablet"),
            ("Propranolol", "Beta Blocker", "Tablet"),
            ("Diazepam", "Benzodiazepine", "Tablet"),
            ("Clonazepam", "Benzodiazepine", "Tablet"),
            ("Levodopa", "Antiparkinsonian", "Tablet"),
            ("Donepezil", "Cholinesterase Inhibitor", "Tablet"),
            ("Dexamethasone", "Corticosteroid", "Injection"),
            ("Prednisolone", "Corticosteroid", "Tablet"),
            ("Salbutamol", "Bronchodilator", "Inhaler"),
            ("Cetirizine", "Antihistamine", "Tablet"),
            ("Vitamin D3", "Supplement", "Tablet"),
            ("Folic Acid", "Supplement", "Tablet"),
            ("Iron Supplement", "Supplement", "Tablet"),
            ("ORS", "Rehydration", "Sachet"),
        ]
        cursor.executemany(
            "INSERT INTO medicine (name, category, dosage_form) VALUES (%s, %s, %s)",
            seed_medicines
        )
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS prescription (
            prescription_id INT AUTO_INCREMENT PRIMARY KEY,
            patient_id INT NOT NULL,
            doctor_id INT NOT NULL,
            medicine_id INT NOT NULL,
            dosage_instructions VARCHAR(255) DEFAULT NULL,
            prescribed_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (patient_id) REFERENCES patient(patient_id) ON DELETE CASCADE,
            FOREIGN KEY (doctor_id) REFERENCES doctor(doctor_id),
            FOREIGN KEY (medicine_id) REFERENCES medicine(medicine_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS patient_document (
            document_id INT AUTO_INCREMENT PRIMARY KEY,
            session_id VARCHAR(64) NOT NULL,
            original_filename VARCHAR(255) NOT NULL,
            stored_filename VARCHAR(255) NOT NULL,
            content_type VARCHAR(100) DEFAULT NULL,
            size_bytes INT DEFAULT NULL,
            extracted_text_enc TEXT,
            extracted_fields_enc TEXT,
            uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (session_id) REFERENCES chatbot_session(session_id) ON DELETE CASCADE
        )
    """)
    for col, coldef in (("extracted_text_enc", "TEXT"), ("extracted_fields_enc", "TEXT")):
        cursor.execute("""
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = DATABASE() AND table_name = 'patient_document' AND column_name = %s
        """, (col,))
        if cursor.fetchone()[0] == 0:
            cursor.execute(f"ALTER TABLE patient_document ADD COLUMN {col} {coldef}")
    conn.commit()
    cursor.close()
    conn.close()


def query_db(sql: str, params=None, fetch=True):
    """Execute a SQL query and return results."""
    conn = get_db()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(sql, params or ())
        if fetch:
            return cursor.fetchall()
        conn.commit()
        return cursor.lastrowid
    finally:
        cursor.close()
        conn.close()

def execute_db(sql: str, params=None):
    """Execute a DML statement (INSERT/UPDATE/DELETE)."""
    conn = get_db()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(sql, params or ())
        conn.commit()
        return cursor.lastrowid
    finally:
        cursor.close()
        conn.close()

# ─────────────────────────────────────────────
# Pydantic Models (Request Schemas)
# ─────────────────────────────────────────────
class PatientCreate(BaseModel):
    patient_id: int
    name: str
    age: int
    gender: str
    emergency_level: str

class AdmissionCreate(BaseModel):
    admission_id: int
    patient_id: int
    doctor_id: int
    bed_id: int
    admission_date: str

class DoctorStatusUpdate(BaseModel):
    availability_status: str

class BedStatusUpdate(BaseModel):
    status: str

class DischargeRequest(BaseModel):
    discharge_date: str

class BedCreate(BaseModel):
    bed_id: int
    ward_id: int
    bed_type: str

class InventoryUpdate(BaseModel):
    action: str
    amount: int

class InventoryCreate(BaseModel):
    resource_name: str
    hospital_id: int
    quantity: int
    threshold_level: int

class LoginRequest(BaseModel):
    username: str
    password: str

class LogoutRequest(BaseModel):
    token: str

class NotificationRead(BaseModel):
    is_read: bool = True

class MedicineCreate(BaseModel):
    name: str
    category: Optional[str] = None
    dosage_form: Optional[str] = None

class PrescriptionCreate(BaseModel):
    patient_id: int
    doctor_id: int
    medicine_id: int
    dosage_instructions: Optional[str] = None

class ChatStartRequest(BaseModel):
    language: Optional[str] = 'en'

class ChatMessageRequest(BaseModel):
    session_id: str
    message: str

# ─────────────────────────────────────────────
# AUTH ROUTES
# ─────────────────────────────────────────────

@app.post("/api/login")
def login(req: LoginRequest):
    """Authenticate user and return a session token."""
    users = query_db(
        "SELECT password_hash, role, doctor_id FROM users WHERE username = %s", (req.username,)
    )
    if not users or not verify_password(req.password, users[0]["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    token = secrets.token_hex(32)
    sessions[token] = {
        "username": req.username,
        "role": users[0].get("role", "Admin"),
        "doctor_id": users[0].get("doctor_id")
    }
    return {"token": token, "username": req.username, "role": sessions[token]["role"], "doctor_id": sessions[token]["doctor_id"]}


@app.post("/api/logout")
def logout(req: LogoutRequest):
    """Invalidate a session token."""
    sessions.pop(req.token, None)
    return {"message": "Logged out"}


@app.get("/api/me")
def me(token: str):
    """Return the logged-in user for a given token."""
    if not token or token not in sessions:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user_data = sessions[token]
    if isinstance(user_data, str):
        return {"username": user_data, "role": "Admin", "doctor_id": None}
    return user_data

def get_current_user(authorization: Optional[str] = Header(None)):
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ")[1]
        user_data = sessions.get(token)
        if isinstance(user_data, str):
            return {"username": user_data, "role": "Admin", "doctor_id": None}
        return user_data
    return None


# ─────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────

# ---------- Dashboard ----------
@app.get("/api/dashboard")
def get_dashboard(user: Optional[dict] = Depends(get_current_user)):
    """
    Embedded SQL: Aggregation + subqueries across multiple tables.
    Returns key stats for the dashboard.
    """
    role = user.get("role", "").lower() if user else ""
    if role == "doctor":
        doc_id = user["doctor_id"]
        total_patients = query_db("SELECT COUNT(DISTINCT patient_id) AS cnt FROM admission WHERE doctor_id = %s", (doc_id,))[0]["cnt"]
        active_admissions = query_db("SELECT COUNT(*) AS cnt FROM admission WHERE status = 'Active' AND doctor_id = %s", (doc_id,))[0]["cnt"]
        fatigued_doctors = query_db("SELECT COUNT(*) AS cnt FROM doctor WHERE availability_status = 'Fatigued' AND doctor_id = %s", (doc_id,))[0]["cnt"]
        critical_patients = query_db("SELECT COUNT(*) AS cnt FROM admission a JOIN patient p ON a.patient_id = p.patient_id WHERE a.status = 'Active' AND p.emergency_level = 'Critical' AND a.doctor_id = %s", (doc_id,))[0]["cnt"]
        
        return {
            "total_patients": total_patients,
            "active_admissions": active_admissions,
            "available_beds": 0,
            "occupied_beds": 0,
            "available_doctors": 0,
            "fatigued_doctors": fatigued_doctors,
            "low_stock_items": 0,
            "critical_patients": critical_patients,
            "total_hospitals": 0,
        }
        
    # Total patients
    total_patients = query_db("SELECT COUNT(*) AS cnt FROM patient")[0]["cnt"]

    # Active admissions
    active_admissions = query_db(
        "SELECT COUNT(*) AS cnt FROM admission WHERE status = 'Active'"
    )[0]["cnt"]

    # Available beds
    available_beds = query_db(
        "SELECT COUNT(*) AS cnt FROM bed WHERE status = 'Available'"
    )[0]["cnt"]

    # Occupied beds
    occupied_beds = query_db(
        "SELECT COUNT(*) AS cnt FROM bed WHERE status = 'Occupied'"
    )[0]["cnt"]

    # Available doctors
    available_doctors = query_db(
        "SELECT COUNT(*) AS cnt FROM doctor WHERE availability_status = 'Available'"
    )[0]["cnt"]

    # Low stock items (quantity < threshold_level)
    low_stock = query_db(
        """
        SELECT COUNT(*) AS cnt FROM inventory
        WHERE quantity < threshold_level
        """
    )[0]["cnt"]

    # Fatigued doctors
    fatigued_doctors = query_db(
        "SELECT COUNT(*) AS cnt FROM doctor WHERE availability_status = 'Fatigued'"
    )[0]["cnt"]

    # Critical patients currently admitted
    critical_patients = query_db(
        """
        SELECT COUNT(*) AS cnt
        FROM admission a
        JOIN patient p ON a.patient_id = p.patient_id
        WHERE a.status = 'Active' AND p.emergency_level = 'Critical'
        """
    )[0]["cnt"]

    # Total hospitals
    total_hospitals = query_db("SELECT COUNT(*) AS cnt FROM hospital")[0]["cnt"]

    return {
        "total_patients": total_patients,
        "active_admissions": active_admissions,
        "available_beds": available_beds,
        "occupied_beds": occupied_beds,
        "available_doctors": available_doctors,
        "fatigued_doctors": fatigued_doctors,
        "low_stock_items": low_stock,
        "critical_patients": critical_patients,
        "total_hospitals": total_hospitals,
    }


# ---------- Hospitals ----------
@app.get("/api/hospitals")
def get_hospitals():
    """Get all hospitals with ward and bed counts."""
    sql = """
        SELECT 
            h.hospital_id,
            h.name,
            h.location,
            h.contact_no,
            COUNT(DISTINCT w.ward_id) AS total_wards,
            COUNT(DISTINCT b.bed_id) AS total_beds,
            SUM(CASE WHEN b.status = 'Available' THEN 1 ELSE 0 END) AS available_beds
        FROM hospital h
        LEFT JOIN ward w ON h.hospital_id = w.hospital_id
        LEFT JOIN bed b ON w.ward_id = b.ward_id
        GROUP BY h.hospital_id, h.name, h.location, h.contact_no
        ORDER BY h.hospital_id
    """
    return query_db(sql)


# ---------- Patients ----------
@app.get("/api/patients")
def get_patients(user: Optional[dict] = Depends(get_current_user)):
    """
    Embedded SQL: LEFT JOIN to check if patient is currently admitted.
    """
    role = user.get("role", "").lower() if user else ""
    if role == "doctor":
        doc_id = user["doctor_id"]
        sql = """
            SELECT 
                p.patient_id, p.name, p.age, p.gender, p.emergency_level,
                'Admitted' AS current_status, a.admission_id
            FROM patient p
            JOIN admission a ON p.patient_id = a.patient_id AND a.status = 'Active'
            WHERE a.doctor_id = %s
            ORDER BY 
                CASE p.emergency_level
                    WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 WHEN 'Low' THEN 4 ELSE 5
                END
        """
        return query_db(sql, (doc_id,))
    else:
        sql = """
            SELECT 
                p.patient_id, p.name, p.age, p.gender, p.emergency_level,
                CASE WHEN a.status = 'Active' THEN 'Admitted' ELSE 'Not Admitted' END AS current_status,
                a.admission_id
            FROM patient p
            LEFT JOIN admission a ON p.patient_id = a.patient_id AND a.status = 'Active'
            ORDER BY 
                CASE p.emergency_level
                    WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 WHEN 'Low' THEN 4 ELSE 5
                END
        """
    return query_db(sql)


@app.post("/api/patients")
def create_patient(patient: PatientCreate):
    """Add a new patient."""
    # Check for duplicate
    existing = query_db(
        "SELECT patient_id FROM patient WHERE patient_id = %s",
        (patient.patient_id,)
    )
    if existing:
        raise HTTPException(status_code=400, detail="Patient ID already exists")

    sql = """
        INSERT INTO patient (patient_id, name, age, gender, emergency_level)
        VALUES (%s, %s, %s, %s, %s)
    """
    execute_db(sql, (
        patient.patient_id, patient.name, patient.age,
        patient.gender, patient.emergency_level
    ))
    return {"message": "Patient added successfully", "patient_id": patient.patient_id}

@app.get("/api/patients/{patient_id}")
def get_patient(patient_id: int):
    """Get a single patient's details with admission history."""
    patient = query_db(
        "SELECT * FROM patient WHERE patient_id = %s", (patient_id,)
    )
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    history = query_db(
        """
        SELECT 
            a.admission_id, a.admission_date, a.discharge_date, a.status,
            d.name AS doctor_name, d.specialization,
            b.bed_type, w.ward_type,
            h.name AS hospital_name
        FROM admission a
        JOIN doctor d ON a.doctor_id = d.doctor_id
        JOIN bed b ON a.bed_id = b.bed_id
        JOIN ward w ON b.ward_id = w.ward_id
        JOIN hospital h ON w.hospital_id = h.hospital_id
        WHERE a.patient_id = %s
        ORDER BY a.admission_date DESC
        """,
        (patient_id,)
    )
    return {"patient": patient[0], "admission_history": history}


# ---------- Doctors ----------
@app.get("/api/doctors")
def get_doctors():
    """Get all doctors with their active patient count."""
    sql = """
        SELECT 
            d.doctor_id,
            d.name,
            d.specialization,
            d.availability_status,
            COUNT(a.admission_id) AS active_patients
        FROM doctor d
        LEFT JOIN admission a ON d.doctor_id = a.doctor_id AND a.status = 'Active'
        GROUP BY d.doctor_id, d.name, d.specialization, d.availability_status
        ORDER BY d.doctor_id
    """
    return query_db(sql)

@app.put("/api/doctors/{doctor_id}/status")
def update_doctor_status(doctor_id: int, body: DoctorStatusUpdate):
    """Manually update a doctor's availability status."""
    valid = ['Available', 'Busy', 'On Leave', 'Fatigued']
    if body.availability_status not in valid:
        raise HTTPException(status_code=400, detail=f"Status must be one of {valid}")

    existing = query_db(
        "SELECT doctor_id, availability_status FROM doctor WHERE doctor_id = %s", (doctor_id,)
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Doctor not found")
        
    doc = existing[0]
    if doc["availability_status"] == 'Fatigued' and body.availability_status != 'Fatigued':
        raise HTTPException(status_code=400, detail="Cannot manually change status while doctor is fatigued. It will automatically clear after the rest period.")

    if body.availability_status == 'Fatigued':
        execute_db(
            """
            UPDATE doctor 
            SET availability_status = %s, fatigued_until = DATE_ADD(NOW(), INTERVAL 8 HOUR) 
            WHERE doctor_id = %s
            """,
            (body.availability_status, doctor_id)
        )
    else:
        execute_db(
            "UPDATE doctor SET availability_status = %s, fatigued_until = NULL WHERE doctor_id = %s",
            (body.availability_status, doctor_id)
        )
    return {"message": f"Doctor status updated to {body.availability_status}"}


# ---------- Beds ----------
@app.get("/api/beds")
def get_beds():
    """
    Embedded SQL: Multi-table JOIN (bed -> ward -> hospital).
    Returns all beds with location context.
    """
    sql = """
        SELECT 
            b.bed_id,
            b.bed_type,
            b.status,
            w.ward_id,
            w.ward_type,
            h.hospital_id,
            h.name AS hospital_name,
            h.location AS hospital_location
        FROM bed b
        JOIN ward w ON b.ward_id = w.ward_id
        JOIN hospital h ON w.hospital_id = h.hospital_id
        ORDER BY b.status ASC, b.bed_id ASC
    """
    return query_db(sql)

@app.post("/api/beds")
def add_bed(bed: BedCreate):
    """Add a new bed to a ward."""
    valid_types = ['General', 'ICU', 'Private', 'Semi-Private']
    if bed.bed_type not in valid_types:
        raise HTTPException(status_code=400, detail=f"Bed type must be one of {valid_types}")

    # Check bed_id not duplicate
    if query_db("SELECT bed_id FROM bed WHERE bed_id = %s", (bed.bed_id,)):
        raise HTTPException(status_code=400, detail="Bed ID already exists")

    # Check ward exists
    if not query_db("SELECT ward_id FROM ward WHERE ward_id = %s", (bed.ward_id,)):
        raise HTTPException(status_code=404, detail="Ward not found")

    execute_db(
        "INSERT INTO bed (bed_id, ward_id, bed_type, status) VALUES (%s, %s, %s, 'Available')",
        (bed.bed_id, bed.ward_id, bed.bed_type)
    )
    return {"message": "Bed added successfully", "bed_id": bed.bed_id}


@app.delete("/api/beds/{bed_id}")
def delete_bed(bed_id: int):
    """Remove a bed. Blocked if bed is currently Occupied."""
    existing = query_db("SELECT bed_id, status FROM bed WHERE bed_id = %s", (bed_id,))
    if not existing:
        raise HTTPException(status_code=404, detail="Bed not found")
    if existing[0]["status"] == "Occupied":
        raise HTTPException(status_code=400, detail="Cannot delete an occupied bed — discharge the patient first")

    execute_db("DELETE FROM bed WHERE bed_id = %s", (bed_id,))
    return {"message": f"Bed {bed_id} removed successfully"}


@app.put("/api/beds/{bed_id}/status")
def update_bed_status(bed_id: int, body: BedStatusUpdate):
    """Manually update bed status."""
    valid = ['Available', 'Occupied', 'Maintenance']
    if body.status not in valid:
        raise HTTPException(status_code=400, detail=f"Status must be one of {valid}")

    existing = query_db("SELECT bed_id FROM bed WHERE bed_id = %s", (bed_id,))
    if not existing:
        raise HTTPException(status_code=404, detail="Bed not found")

    execute_db(
        "UPDATE bed SET status = %s WHERE bed_id = %s",
        (body.status, bed_id)
    )
    return {"message": "Bed status updated"}


# ---------- Pharmacy (medicines & prescriptions) ----------
@app.get("/api/medicines")
def get_medicines(search: Optional[str] = None, user: Optional[dict] = Depends(get_current_user)):
    """List medicines, optionally filtered for the prescribing autocomplete."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    if search:
        return query_db(
            "SELECT medicine_id, name, category, dosage_form FROM medicine WHERE name LIKE %s ORDER BY name LIMIT 20",
            (f"%{search}%",)
        )
    return query_db("SELECT medicine_id, name, category, dosage_form FROM medicine ORDER BY name")


@app.post("/api/medicines")
def add_medicine(med: MedicineCreate, user: Optional[dict] = Depends(get_current_user)):
    """Add a new medicine to the catalog — Admin only."""
    if not user or user.get("role", "").lower() != "admin":
        raise HTTPException(status_code=401, detail="Admin login required")
    if query_db("SELECT medicine_id FROM medicine WHERE name = %s", (med.name,)):
        raise HTTPException(status_code=400, detail="Medicine already exists")
    medicine_id = execute_db(
        "INSERT INTO medicine (name, category, dosage_form) VALUES (%s,%s,%s)",
        (med.name, med.category, med.dosage_form)
    )
    return {"message": "Medicine added", "medicine_id": medicine_id}


@app.get("/api/prescriptions")
def list_prescriptions(user: Optional[dict] = Depends(get_current_user)):
    """Full prescribing history — which patient took what medicine, prescribed by whom."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    role = user.get("role", "").lower()
    if role == "doctor":
        return query_db(
            """SELECT pr.prescription_id, pr.dosage_instructions, pr.prescribed_at,
                      p.patient_id, p.name AS patient_name,
                      d.doctor_id, d.name AS doctor_name,
                      m.medicine_id, m.name AS medicine_name, m.dosage_form
               FROM prescription pr
               JOIN patient p ON p.patient_id = pr.patient_id
               JOIN doctor d ON d.doctor_id = pr.doctor_id
               JOIN medicine m ON m.medicine_id = pr.medicine_id
               WHERE pr.doctor_id = %s
               ORDER BY pr.prescribed_at DESC""",
            (user["doctor_id"],)
        )
    return query_db(
        """SELECT pr.prescription_id, pr.dosage_instructions, pr.prescribed_at,
                  p.patient_id, p.name AS patient_name,
                  d.doctor_id, d.name AS doctor_name,
                  m.medicine_id, m.name AS medicine_name, m.dosage_form
           FROM prescription pr
           JOIN patient p ON p.patient_id = pr.patient_id
           JOIN doctor d ON d.doctor_id = pr.doctor_id
           JOIN medicine m ON m.medicine_id = pr.medicine_id
           ORDER BY pr.prescribed_at DESC"""
    )


@app.get("/api/prescriptions/patient/{patient_id}")
def get_patient_prescriptions(patient_id: int, user: Optional[dict] = Depends(get_current_user)):
    """A single patient's medication history."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    return query_db(
        """SELECT pr.prescription_id, pr.dosage_instructions, pr.prescribed_at,
                  d.name AS doctor_name, m.name AS medicine_name, m.dosage_form
           FROM prescription pr
           JOIN doctor d ON d.doctor_id = pr.doctor_id
           JOIN medicine m ON m.medicine_id = pr.medicine_id
           WHERE pr.patient_id = %s
           ORDER BY pr.prescribed_at DESC""",
        (patient_id,)
    )


@app.post("/api/prescriptions")
def create_prescription(rx: PrescriptionCreate, user: Optional[dict] = Depends(get_current_user)):
    """Doctor prescribes a medicine to a patient — recorded in the patient's history."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    if not query_db("SELECT patient_id FROM patient WHERE patient_id = %s", (rx.patient_id,)):
        raise HTTPException(status_code=404, detail="Patient not found")
    if not query_db("SELECT doctor_id FROM doctor WHERE doctor_id = %s", (rx.doctor_id,)):
        raise HTTPException(status_code=404, detail="Doctor not found")
    if not query_db("SELECT medicine_id FROM medicine WHERE medicine_id = %s", (rx.medicine_id,)):
        raise HTTPException(status_code=404, detail="Medicine not found")
    prescription_id = execute_db(
        "INSERT INTO prescription (patient_id, doctor_id, medicine_id, dosage_instructions) VALUES (%s,%s,%s,%s)",
        (rx.patient_id, rx.doctor_id, rx.medicine_id, rx.dosage_instructions)
    )
    return {"message": "Medicine prescribed successfully", "prescription_id": prescription_id}


# ---------- Admissions ----------
@app.get("/api/admissions")
def get_admissions(user: Optional[dict] = Depends(get_current_user)):
    """
    Embedded SQL: Complex multi-table JOIN across 6 tables.
    Returns full admission details.
    """
    role = user.get("role", "").lower() if user else ""
    if role == "doctor":
        doc_id = user["doctor_id"]
        sql = """
            SELECT 
                a.admission_id, a.admission_date, a.discharge_date, a.status,
                p.patient_id, p.name AS patient_name, p.age AS patient_age, p.emergency_level,
                d.doctor_id, d.name AS doctor_name, d.specialization,
                b.bed_id, b.bed_type, w.ward_type, h.name AS hospital_name
            FROM admission a
            JOIN patient p ON p.patient_id = a.patient_id
            JOIN doctor d ON d.doctor_id = a.doctor_id
            JOIN bed b ON b.bed_id = a.bed_id
            JOIN ward w ON w.ward_id = b.ward_id
            JOIN hospital h ON h.hospital_id = w.hospital_id
            WHERE a.doctor_id = %s
            ORDER BY CASE a.status WHEN 'Active' THEN 0 ELSE 1 END, a.admission_date DESC
        """
        return query_db(sql, (doc_id,))
    else:
        sql = """
            SELECT 
                a.admission_id, a.admission_date, a.discharge_date, a.status,
                p.patient_id, p.name AS patient_name, p.age AS patient_age, p.emergency_level,
                d.doctor_id, d.name AS doctor_name, d.specialization,
                b.bed_id, b.bed_type, w.ward_type, h.name AS hospital_name
            FROM admission a
            JOIN patient p ON p.patient_id = a.patient_id
            JOIN doctor d ON d.doctor_id = a.doctor_id
            JOIN bed b ON b.bed_id = a.bed_id
            JOIN ward w ON w.ward_id = b.ward_id
            JOIN hospital h ON h.hospital_id = w.hospital_id
            ORDER BY CASE a.status WHEN 'Active' THEN 0 ELSE 1 END, a.admission_date DESC
        """
    return query_db(sql)

@app.post("/api/admissions")
def create_admission(admission: AdmissionCreate):
    """
    Admit a patient.
    NOTE: Trigger trg_after_admission_insert fires automatically
    to set bed -> Occupied and doctor -> Busy.
    """

    # Validate patient exists and get their emergency level
    p_info = query_db("SELECT emergency_level FROM patient WHERE patient_id = %s", (admission.patient_id,))
    if not p_info:
        raise HTTPException(status_code=404, detail="Patient not found")
    e_level = p_info[0]["emergency_level"]

    # Check if doctor is fatigued and validate specialization
    doc = query_db("SELECT availability_status, specialization FROM doctor WHERE doctor_id = %s", (admission.doctor_id,))
    if not doc:
        raise HTTPException(status_code=404, detail="Doctor not found")
    if doc[0]["availability_status"] == 'Fatigued':
        raise HTTPException(status_code=400, detail="Doctor is fatigued and cannot accept new patients")
    if doc[0]["specialization"] not in ALLOWED_DOCTORS.get(e_level, []):
        raise HTTPException(status_code=400, detail=f"A {e_level} patient cannot be assigned to a {doc[0]['specialization']} specialist.")

    # Check patient not already admitted
    active = query_db(
        "SELECT admission_id FROM admission WHERE patient_id = %s AND status = 'Active'",
        (admission.patient_id,)
    )
    if active:
        raise HTTPException(status_code=400, detail="Patient already has an active admission")

    # Check bed is Available and validate bed type
    bed = query_db(
        "SELECT status, bed_type FROM bed WHERE bed_id = %s", (admission.bed_id,)
    )
    if not bed:
        raise HTTPException(status_code=404, detail="Bed not found")
    if bed[0]["status"] != "Available":
        raise HTTPException(status_code=400,
                            detail=f"Bed is not available (current status: {bed[0]['status']})")
    if bed[0]["bed_type"] not in ALLOWED_BEDS.get(e_level, []):
        raise HTTPException(status_code=400, detail=f"{e_level} severity patients cannot be placed in a {bed[0]['bed_type']} bed.")

    # Check admission ID not duplicate
    if query_db("SELECT admission_id FROM admission WHERE admission_id = %s",
                (admission.admission_id,)):
        raise HTTPException(status_code=400, detail="Admission ID already exists")

    sql = """
        INSERT INTO admission (admission_id, admission_date, discharge_date, status,
                               patient_id, doctor_id, bed_id)
        VALUES (%s, NOW(), NULL, 'Active', %s, %s, %s)
    """
    try:
        execute_db(sql, (
            admission.admission_id,
            admission.patient_id, admission.doctor_id, admission.bed_id
        ))
    except mysql_errors.IntegrityError as e:
        if "bed_id" in str(e):
            raise HTTPException(status_code=400,
                detail="This bed is already assigned to another active admission. Please select a different bed.")
        if "admission_id" in str(e):
            raise HTTPException(status_code=400,
                detail="Admission ID already in use. Please use a different ID.")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")

    # Fatigue check logic
    if e_level == "Critical":
        critical_count = query_db("""
            SELECT COUNT(*) AS cnt FROM admission a
            JOIN patient p ON a.patient_id = p.patient_id
            WHERE a.doctor_id = %s 
              AND p.emergency_level = 'Critical'
              AND a.admission_date >= DATE_SUB(NOW(), INTERVAL 12 HOUR)
        """, (admission.doctor_id,))[0]["cnt"]
        
        if critical_count >= 5:
            execute_db("""
                UPDATE doctor 
                SET availability_status = 'Fatigued',
                    fatigued_until = DATE_ADD(NOW(), INTERVAL 8 HOUR)
                WHERE doctor_id = %s
            """, (admission.doctor_id,))

    return {"message": "Patient admitted successfully. Bed and doctor status updated by trigger."}

@app.put("/api/admissions/{admission_id}/discharge")
def discharge_patient(admission_id: int, body: DischargeRequest):
    """
    Discharge a patient.
    NOTE: Trigger trg_after_discharge_update fires automatically
    to free the bed and (if no other active patients) reset doctor status.
    """
    admission = query_db(
        "SELECT * FROM admission WHERE admission_id = %s", (admission_id,)
    )
    if not admission:
        raise HTTPException(status_code=404, detail="Admission not found")
    if admission[0]["status"] == "Discharged":
        raise HTTPException(status_code=400, detail="Patient already discharged")

    execute_db(
        """
        UPDATE admission
        SET status = 'Discharged', discharge_date = %s
        WHERE admission_id = %s
        """,
        (body.discharge_date, admission_id)
    )
    # Trigger fires here automatically (trg_after_discharge_update)
    return {"message": "Patient discharged. Bed freed and doctor status updated by trigger."}


# ---------- Inventory ----------
@app.get("/api/inventory")
def get_inventory():
    """
    Embedded SQL: JOIN with resource table + computed low_stock flag.
    Shows inventory with alert when quantity < threshold.
    """
    sql = """
        SELECT 
            i.inventory_id,
            r.resource_name,
            i.quantity,
            i.threshold_level,
            h.name AS hospital_name,
            h.location,
            CASE WHEN i.quantity < i.threshold_level THEN TRUE ELSE FALSE END AS low_stock,
            ROUND((i.quantity / i.threshold_level) * 100, 1) AS stock_percent
        FROM inventory i
        JOIN resource r ON i.resource_id = r.resource_id
        JOIN hospital h ON i.hospital_id = h.hospital_id
        ORDER BY low_stock DESC, i.quantity ASC
    """
    return query_db(sql)

@app.put("/api/inventory/{inventory_id}")
def update_inventory_stock(
    inventory_id: int,
    update: InventoryUpdate,
    user: Optional[dict] = Depends(get_current_user)
):
    """
    Update stock quantity safely (prevent going below zero).
    Role-based enforcement:
      - Admin  → may only 'add' (restock).
      - Doctor → may only 'use' (consume).
    The trg_inventory_check trigger fires automatically on any UPDATE
    to inventory.quantity, so low-stock notifications are unaffected.
    """
    role = user.get("role", "").lower() if user else "admin"

    # --- Role-based action guard ---
    if update.action == 'use' and role != 'doctor':
        raise HTTPException(
            status_code=403,
            detail="Only doctors are authorised to consume inventory items."
        )
    if update.action == 'add' and role == 'doctor':
        raise HTTPException(
            status_code=403,
            detail="Doctors cannot restock inventory. Please contact an admin."
        )

    inv = query_db("SELECT quantity FROM inventory WHERE inventory_id = %s", (inventory_id,))
    if not inv:
        raise HTTPException(status_code=404, detail="Inventory item not found")

    current_qty = inv[0]["quantity"]
    new_qty = current_qty

    if update.action == 'use':
        if current_qty < update.amount:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot use {update.amount}: Only {current_qty} in stock."
            )
        new_qty -= update.amount
    elif update.action == 'add':
        new_qty += update.amount
    else:
        raise HTTPException(status_code=400, detail="Action must be 'use' or 'add'")

    # This UPDATE fires trg_inventory_check automatically on the DB side
    execute_db("UPDATE inventory SET quantity = %s WHERE inventory_id = %s", (new_qty, inventory_id))
    return {"message": "Stock updated successfully", "new_quantity": new_qty}

@app.post("/api/inventory")
def create_inventory_item(item: InventoryCreate):
    """Register a completely new resource or track an existing one for a specific hospital."""
    # Find or create resource
    res = query_db("SELECT resource_id FROM resource WHERE LOWER(resource_name) = LOWER(%s)", (item.resource_name,))
    
    if res:
        res_id = res[0]["resource_id"]
    else:
        max_res = query_db("SELECT IFNULL(MAX(resource_id), 0) as m FROM resource")[0]["m"]
        res_id = max_res + 1
        execute_db("INSERT INTO resource (resource_id, resource_name) VALUES (%s, %s)", (res_id, item.resource_name))
        
    # Check if this hospital already tracks this resource
    existing_inv = query_db("SELECT inventory_id FROM inventory WHERE hospital_id = %s AND resource_id = %s", (item.hospital_id, res_id))
    if existing_inv:
        raise HTTPException(status_code=400, detail=f"This hospital already tracks '{item.resource_name}'. Please update its stock instead.")
        
    max_inv = query_db("SELECT IFNULL(MAX(inventory_id), 0) as m FROM inventory")[0]["m"]
    inv_id = max_inv + 1
    
    execute_db("""
        INSERT INTO inventory (inventory_id, quantity, threshold_level, hospital_id, resource_id) 
        VALUES (%s, %s, %s, %s, %s)
    """, (inv_id, item.quantity, item.threshold_level, item.hospital_id, res_id))
    
    return {"message": "New inventory item registered successfully."}


# ---------- Wards ----------
@app.get("/api/wards")
def get_wards():
    """Get all wards with bed availability."""
    sql = """
        SELECT 
            w.ward_id,
            w.ward_type,
            w.capacity,
            COUNT(b.bed_id) AS total_beds,
            SUM(CASE WHEN b.status = 'Available' THEN 1 ELSE 0 END) AS available_beds,
            SUM(CASE WHEN b.status = 'Occupied' THEN 1 ELSE 0 END) AS occupied_beds
        FROM ward w
        LEFT JOIN bed b ON w.ward_id = b.ward_id
        GROUP BY w.ward_id, w.ward_type, w.capacity
        ORDER BY w.ward_id
    """
    return query_db(sql)


# ---------- Available Options for Forms ----------
@app.get("/api/available-beds")
def get_available_beds():
    """Get only available beds for admission form.
    Double-checks against the admission table to exclude beds
    that have an active admission (even if status not yet updated).
    """
    sql = """
        SELECT b.bed_id, b.bed_type, w.ward_type
        FROM bed b
        JOIN ward w ON b.ward_id = w.ward_id
        WHERE b.status = 'Available'
          AND b.bed_id NOT IN (
              SELECT bed_id FROM admission WHERE status = 'Active'
          )
        ORDER BY b.bed_id
    """
    return query_db(sql)

@app.get("/api/available-doctors")
def get_available_doctors():
    """Get only available doctors for admission form."""
    sql = """
        SELECT doctor_id, name, specialization
        FROM doctor
        WHERE availability_status = 'Available'
        ORDER BY doctor_id
    """
    return query_db(sql)

@app.get("/api/unadmitted-patients")
def get_unadmitted_patients():
    """Get patients without active admission for admission form."""
    sql = """
        SELECT p.patient_id, p.name, p.age, p.emergency_level
        FROM patient p
        WHERE p.patient_id NOT IN (
            SELECT patient_id FROM admission WHERE status = 'Active'
        )
        ORDER BY 
            CASE p.emergency_level
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END
    """
    return query_db(sql)



# ─────────────────────────────────────────────
# REPORT ENDPOINTS (Section 9 of Project Doc)
# ─────────────────────────────────────────────

@app.get("/api/reports/emergency-readiness")
def report_emergency_readiness():
    """
    Section 9E: Hospital-wise bed occupancy & emergency readiness report.
    Shows each hospital's total/available/occupied beds + resource status.
    """
    sql = """
        SELECT
            h.hospital_id,
            COUNT(DISTINCT w.ward_id)  AS total_wards,
            COUNT(DISTINCT b.bed_id)   AS total_beds,
            SUM(CASE WHEN b.status = 'Available'   THEN 1 ELSE 0 END) AS available_beds,
            SUM(CASE WHEN b.status = 'Occupied'    THEN 1 ELSE 0 END) AS occupied_beds,
            SUM(CASE WHEN b.status = 'Maintenance' THEN 1 ELSE 0 END) AS maintenance_beds,
            ROUND(
                SUM(CASE WHEN b.status = 'Occupied' THEN 1 ELSE 0 END) * 100.0
                / NULLIF(COUNT(DISTINCT b.bed_id), 0), 1
            ) AS occupancy_pct,
            (SELECT COUNT(*) FROM inventory i
             WHERE i.hospital_id = h.hospital_id
               AND i.quantity <= i.threshold_level) AS low_stock_count,
            (SELECT COUNT(*) FROM admission a
              JOIN bed bb ON a.bed_id = bb.bed_id
              JOIN ward ww ON bb.ward_id = ww.ward_id
             WHERE ww.hospital_id = h.hospital_id
               AND a.status = 'Active') AS active_admissions
        FROM hospital h
        LEFT JOIN ward w  ON h.hospital_id = w.hospital_id
        LEFT JOIN bed  b  ON w.ward_id = b.ward_id
        GROUP BY h.hospital_id
        ORDER BY h.hospital_id
    """
    return query_db(sql)


@app.get("/api/reports/doctor-patients")
def report_doctor_patients():
    """
    Section 9D: List all doctors with their currently assigned patients.
    """
    sql = """
        SELECT
            d.doctor_id,
            d.name          AS doctor_name,
            d.specialization,
            d.availability_status,
            p.patient_id,
            p.name          AS patient_name,
            p.age,
            p.emergency_level,
            a.admission_id,
            a.admission_date,
            b.bed_type,
            w.ward_type,
            h.name          AS hospital_name
        FROM doctor d
        JOIN admission a  ON d.doctor_id  = a.doctor_id  AND a.status = 'Active'
        JOIN patient   p  ON a.patient_id = p.patient_id
        JOIN bed       b  ON a.bed_id     = b.bed_id
        JOIN ward      w  ON b.ward_id    = w.ward_id
        JOIN hospital  h  ON w.hospital_id = h.hospital_id
        ORDER BY d.doctor_id, p.emergency_level
    """
    return query_db(sql)


@app.get("/api/reports/daily-stats")
def report_daily_stats():
    """
    Section 9E: Daily admission and discharge counts for the last 30 days.
    """
    sql = """
        SELECT
            dates.day,
            COALESCE(adm.admissions, 0) AS admissions,
            COALESCE(dis.discharges, 0) AS discharges
        FROM (
            SELECT DATE(admission_date) AS day FROM admission
            UNION
            SELECT DATE(discharge_date) AS day FROM admission WHERE discharge_date IS NOT NULL
        ) dates
        LEFT JOIN (
            SELECT DATE(admission_date) AS day, COUNT(*) AS admissions
            FROM admission GROUP BY DATE(admission_date)
        ) adm ON dates.day = adm.day
        LEFT JOIN (
            SELECT DATE(discharge_date) AS day, COUNT(*) AS discharges
            FROM admission WHERE discharge_date IS NOT NULL
            GROUP BY DATE(discharge_date)
        ) dis ON dates.day = dis.day
        ORDER BY dates.day DESC
        LIMIT 30
    """
    return query_db(sql)


@app.get("/api/reports/resource-shortage")
def report_resource_shortage():
    """
    Section 9C: Resources falling below threshold — shortage alerts.
    """
    sql = """
        SELECT
            h.name              AS hospital_name,
            h.location,
            r.resource_name,
            i.quantity,
            i.threshold_level,
            (i.threshold_level - i.quantity) AS shortage_amount,
            ROUND((i.quantity / i.threshold_level) * 100, 1) AS stock_pct
        FROM inventory i
        JOIN resource r  ON i.resource_id  = r.resource_id
        JOIN hospital h  ON i.hospital_id  = h.hospital_id
        WHERE i.quantity < i.threshold_level
        ORDER BY shortage_amount DESC
    """
    return query_db(sql)


# ─────────────────────────────────────────────
# Serve Frontend Static Files
# ─────────────────────────────────────────────
static_path = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=static_path), name="static")

@app.get("/login")
def serve_login():
    return FileResponse(
        os.path.join(static_path, "login.html"),
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0"
        }
    )

@app.get("/")
def serve_frontend():
    return FileResponse(
        os.path.join(static_path, "index.html"),
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0"
        }
    )


# ─────────────────────────────────────────────
# Run Server
# ─────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
# ─────────────────────────────────────────────
# NOTIFICATIONS (INVENTORY ALERTS)
# ─────────────────────────────────────────────

@app.get("/api/notifications")
def get_notifications(unread_only: bool = True):
    """Fetch system notifications/alerts."""
    if unread_only:
        return query_db("SELECT * FROM notification WHERE is_read = FALSE ORDER BY created_at DESC")
    return query_db("SELECT * FROM notification ORDER BY created_at DESC LIMIT 50")

@app.post("/api/notifications/{notif_id}/read")
def mark_notification_read(notif_id: int):
    """Mark an alert as read/dismissed."""
    execute_db("UPDATE notification SET is_read = TRUE WHERE notification_id = %s", (notif_id,))
    return {"message": "Notification dismissed"}


def _auto_admit_from_chatbot(ctx: dict, urgency: str):
    """Turn a completed screening report into a real admission: creates the
    patient record and assigns the first available doctor/bed the hospital's
    own urgency rules (ALLOWED_DOCTORS/ALLOWED_BEDS) allow, preferring a
    Neurology specialist whenever that's one of the allowed specializations
    for this urgency tier. Skipped for "Low" urgency (the "no need to see a
    neurologist" verdicts) -- admitting every screening would flood real bed
    capacity for cases the bot itself judged non-urgent.
    Returns a dict describing what happened; never raises -- a chatbot
    conversation finishing is not blocked by admission logistics."""
    if urgency not in ALLOWED_DOCTORS or urgency == "Low":
        return {"admitted": False, "reason": "not_urgent"}

    name = ctx.get("name") or "Unknown"
    age = ctx.get("age")
    gender = ctx.get("gender") if ctx.get("gender") in ("Male", "Female", "Other") else "Other"

    specialization_candidates = ALLOWED_DOCTORS[urgency]
    if "Neurology" in specialization_candidates:
        specialization_candidates = ["Neurology"] + [s for s in specialization_candidates if s != "Neurology"]

    doctor = None
    for spec in specialization_candidates:
        rows = query_db(
            "SELECT doctor_id, name, specialization FROM doctor WHERE specialization = %s AND availability_status = 'Available' ORDER BY doctor_id LIMIT 1",
            (spec,)
        )
        if rows:
            doctor = rows[0]
            break
    if not doctor:
        return {"admitted": False, "reason": "no_doctor_available"}

    bed_types = ALLOWED_BEDS.get(urgency, [])
    if not bed_types:
        return {"admitted": False, "reason": "no_bed_available"}
    placeholders = ",".join(["%s"] * len(bed_types))
    beds = query_db(
        f"SELECT bed_id, bed_type FROM bed WHERE bed_type IN ({placeholders}) AND status = 'Available' ORDER BY bed_id LIMIT 1",
        tuple(bed_types)
    )
    if not beds:
        return {"admitted": False, "reason": "no_bed_available"}
    bed = beds[0]

    new_patient_id = query_db("SELECT COALESCE(MAX(patient_id), 2000) + 1 AS next_id FROM patient")[0]["next_id"]
    execute_db(
        "INSERT INTO patient (patient_id, name, age, gender, emergency_level) VALUES (%s,%s,%s,%s,%s)",
        (new_patient_id, name, age, gender, urgency)
    )

    new_admission_id = query_db("SELECT COALESCE(MAX(admission_id), 9000) + 1 AS next_id FROM admission")[0]["next_id"]
    try:
        execute_db(
            """INSERT INTO admission (admission_id, admission_date, discharge_date, status, patient_id, doctor_id, bed_id)
               VALUES (%s, NOW(), NULL, 'Active', %s, %s, %s)""",
            (new_admission_id, new_patient_id, doctor["doctor_id"], bed["bed_id"])
        )
    except Exception:
        return {"admitted": False, "reason": "admission_insert_failed", "patient_id": new_patient_id}

    return {
        "admitted": True,
        "patient_id": new_patient_id,
        "admission_id": new_admission_id,
        "doctor_id": doctor["doctor_id"],
        "doctor_name": doctor["name"],
        "specialization": doctor["specialization"],
        "bed_id": bed["bed_id"],
        "bed_type": bed["bed_type"],
    }


def _merge_document_fields_into_session(session_id: str, fields: dict):
    """Fold whatever the uploaded document told us into the in-progress
    chatbot session, using the same 'only fill what's still missing'
    philosophy as the chat-side opportunistic extraction -- a document
    never overwrites something the patient already told the bot directly."""
    if not fields:
        return
    sess_rows = query_db("SELECT context_enc FROM chatbot_session WHERE session_id = %s", (session_id,))
    if not sess_rows:
        return
    ctx = json.loads(cb.decrypt_text(sess_rows[0]["context_enc"]) or "{}")
    changed = False

    if not ctx.get("name") and fields.get("name"):
        ctx["name"] = fields["name"][:100]
        changed = True
    if not ctx.get("age") and fields.get("age"):
        m = re.search(r"\d{1,3}", fields["age"])
        if m and 0 < int(m.group()) < 120:
            ctx["age"] = int(m.group())
            changed = True
    if not ctx.get("gender") and fields.get("gender"):
        g = cb.parse_gender(fields["gender"])
        if g:
            ctx["gender"] = g
            changed = True
    if not ctx.get("history"):
        parts = []
        for label, key in (("Diagnosis", "diagnosis"), ("History", "history"),
                           ("Medications", "medications"), ("Allergies", "allergies")):
            if fields.get(key):
                parts.append(f"{label} (from document): {fields[key]}")
        if parts:
            ctx["history"] = "; ".join(parts)
            changed = True

    if changed:
        execute_db(
            "UPDATE chatbot_session SET context_enc = %s WHERE session_id = %s",
            (cb.encrypt_text(json.dumps(ctx)), session_id)
        )


# ─────────────────────────────────────────────
# NEUROLOGY ASSISTANT CHATBOT
# ─────────────────────────────────────────────
# Public endpoints (start/message) — patients use this kiosk-style, before
# any staff login. Report-viewing endpoints require an authenticated
# Admin/Doctor session (role-based access to PHI).

@app.post("/api/chatbot/start")
def chatbot_start(req: ChatStartRequest):
    """Begin a new screening session and return the opening greeting."""
    session_id = uuid.uuid4().hex
    lang = req.language if req.language in ("en", "hi") else "en"
    ctx = {}
    reply = cb.tr("greeting", lang, ctx)

    execute_db(
        """INSERT INTO chatbot_session (session_id, language, state, context_enc, status)
           VALUES (%s, %s, 'triage_entry', %s, 'In Progress')""",
        (session_id, lang, cb.encrypt_text(json.dumps(ctx)))
    )
    execute_db(
        "INSERT INTO chatbot_message (session_id, sender, message_enc) VALUES (%s, 'bot', %s)",
        (session_id, cb.encrypt_text(reply))
    )
    return {"session_id": session_id, "reply": reply, "language": lang, "completed": False}


@app.post("/api/chatbot/message")
def chatbot_message(req: ChatMessageRequest):
    """Advance the conversation by one turn; persists messages (encrypted) and, on completion, a symptom_report."""
    sess_rows = query_db("SELECT * FROM chatbot_session WHERE session_id = %s", (req.session_id,))
    if not sess_rows:
        raise HTTPException(status_code=404, detail="Chat session not found or expired. Please start a new conversation.")
    sess = sess_rows[0]

    ctx = json.loads(cb.decrypt_text(sess["context_enc"]) or "{}")
    lang = cb.detect_lang(req.message, sess["language"] or "en")

    execute_db(
        "INSERT INTO chatbot_message (session_id, sender, message_enc) VALUES (%s, 'user', %s)",
        (req.session_id, cb.encrypt_text(req.message))
    )

    new_state, new_ctx, reply, completed = cb.handle_turn(sess["state"], ctx, req.message, lang)

    execute_db(
        """UPDATE chatbot_session SET state=%s, context_enc=%s, language=%s, status=%s
           WHERE session_id=%s""",
        (new_state, cb.encrypt_text(json.dumps(new_ctx)), lang,
         'Completed' if completed else 'In Progress', req.session_id)
    )
    execute_db(
        "INSERT INTO chatbot_message (session_id, sender, message_enc) VALUES (%s, 'bot', %s)",
        (req.session_id, cb.encrypt_text(reply))
    )

    report_id = None
    admission_result = None
    if completed:
        existing = query_db("SELECT report_id FROM symptom_report WHERE session_id = %s", (req.session_id,))
        if not existing:
            urgency = new_ctx.get("urgency", "Low")
            admission_result = _auto_admit_from_chatbot(new_ctx, urgency)
            linked_patient_id = admission_result.get("patient_id") if admission_result.get("admitted") else None

            report_id = execute_db(
                """INSERT INTO symptom_report
                   (session_id, patient_name_enc, age, gender, phone_enc, symptoms_enc, history_enc,
                    medications_enc, concerns_enc, urgency, language, status, linked_patient_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'Pending Review',%s)""",
                (
                    req.session_id,
                    cb.encrypt_text(new_ctx.get("name", "Unknown")),
                    new_ctx.get("age"),
                    new_ctx.get("gender"),
                    cb.encrypt_text(new_ctx.get("phone")),
                    cb.encrypt_text(json.dumps(cb.build_symptom_list(new_ctx))),
                    cb.encrypt_text(new_ctx.get("history", "")),
                    cb.encrypt_text(new_ctx.get("medications", "")),
                    cb.encrypt_text(new_ctx.get("concerns", "")),
                    urgency,
                    lang,
                    linked_patient_id,
                )
            )
            if admission_result.get("admitted"):
                doctor_label = admission_result["doctor_name"]
                note = (
                    f"\n\n🛏️ You've been admitted under {doctor_label} "
                    f"({admission_result['specialization']}), Bed #{admission_result['bed_id']} "
                    f"({admission_result['bed_type']} ward)."
                    if lang == "en" else
                    f"\n\n🛏️ आपको {doctor_label} ({admission_result['specialization']}) के अधीन, "
                    f"बेड #{admission_result['bed_id']} ({admission_result['bed_type']} वार्ड) में भर्ती किया गया है।"
                )
                reply += note
        else:
            report_id = existing[0]["report_id"]

    return {"reply": reply, "state": new_state, "completed": completed, "language": lang,
            "report_id": report_id, "admission": admission_result}


@app.get("/api/chatbot/reports")
def chatbot_list_reports(user: Optional[dict] = Depends(get_current_user)):
    """List all patient screening reports — Admin/Doctor only (role-based PHI access)."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required to view patient screening reports")
    rows = query_db("""
        SELECT report_id, session_id, patient_name_enc, age, gender, urgency,
               status, reviewed_by, language, created_at
        FROM symptom_report
        ORDER BY FIELD(urgency,'Critical','High','Medium','Low'), created_at DESC
    """)
    for r in rows:
        r["patient_name"] = cb.decrypt_text(r.pop("patient_name_enc"))
    return rows


@app.get("/api/chatbot/reports/{report_id}")
def chatbot_get_report(report_id: int, user: Optional[dict] = Depends(get_current_user)):
    """Full decrypted screening report for doctor review — Admin/Doctor only."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    rows = query_db("SELECT * FROM symptom_report WHERE report_id = %s", (report_id,))
    if not rows:
        raise HTTPException(status_code=404, detail="Report not found")
    r = rows[0]
    documents = query_db(
        """SELECT document_id, original_filename, content_type, size_bytes, uploaded_at, extracted_fields_enc
           FROM patient_document WHERE session_id = %s ORDER BY uploaded_at DESC""",
        (r["session_id"],)
    )
    for d in documents:
        fields_enc = d.pop("extracted_fields_enc", None)
        d["extracted_fields"] = json.loads(cb.decrypt_text(fields_enc) or "{}") if fields_enc else {}
    admission = None
    if r.get("linked_patient_id"):
        rows2 = query_db(
            """SELECT a.admission_id, a.status, d.name AS doctor_name, d.specialization,
                      b.bed_id, b.bed_type
               FROM admission a
               JOIN doctor d ON d.doctor_id = a.doctor_id
               JOIN bed b ON b.bed_id = a.bed_id
               WHERE a.patient_id = %s ORDER BY a.admission_date DESC LIMIT 1""",
            (r["linked_patient_id"],)
        )
        if rows2:
            admission = rows2[0]
    return {
        "report_id": r["report_id"],
        "session_id": r["session_id"],
        "patient_name": cb.decrypt_text(r["patient_name_enc"]),
        "age": r["age"],
        "gender": r["gender"],
        "phone": cb.decrypt_text(r.get("phone_enc")),
        "symptoms": json.loads(cb.decrypt_text(r["symptoms_enc"]) or "[]"),
        "history": cb.decrypt_text(r["history_enc"]),
        "medications": cb.decrypt_text(r["medications_enc"]),
        "concerns": cb.decrypt_text(r["concerns_enc"]),
        "urgency": r["urgency"],
        "status": r["status"],
        "reviewed_by": r["reviewed_by"],
        "created_at": r["created_at"],
        "documents": documents,
        "linked_patient_id": r.get("linked_patient_id"),
        "admission": admission,
    }


@app.put("/api/chatbot/reports/{report_id}/review")
def chatbot_review_report(report_id: int, user: Optional[dict] = Depends(get_current_user)):
    """Mark a screening report as reviewed by the logged-in doctor/admin."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    if not query_db("SELECT report_id FROM symptom_report WHERE report_id = %s", (report_id,)):
        raise HTTPException(status_code=404, detail="Report not found")
    execute_db(
        "UPDATE symptom_report SET status='Reviewed', reviewed_by=%s WHERE report_id=%s",
        (user["username"], report_id)
    )
    return {"message": "Report marked as reviewed"}


@app.post("/api/chatbot/documents")
async def upload_patient_document(session_id: str = Form(...), file: UploadFile = File(...)):
    """Attach a past-medical-history document to an in-progress screening
    session. Public like the other chatbot endpoints (patients use this
    kiosk-style before any login) -- gated only by knowing a live session_id."""
    if not query_db("SELECT session_id FROM chatbot_session WHERE session_id = %s", (session_id,)):
        raise HTTPException(status_code=404, detail="Chat session not found or expired")

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported file type. Allowed: PDF, JPG, PNG, DOC, DOCX")

    contents = await file.read()
    if len(contents) > MAX_UPLOAD_SIZE_BYTES:
        raise HTTPException(status_code=400, detail="File too large (max 10 MB)")

    stored_filename = f"{uuid.uuid4().hex}{ext}"
    with open(os.path.join(UPLOAD_DIR, stored_filename), "wb") as f:
        f.write(contents)

    try:
        extracted_text = doc_extract.extract_text(contents, ext)
        extracted_fields = doc_extract.extract_fields(extracted_text) if extracted_text else {}
    except Exception:
        extracted_text, extracted_fields = "", {}

    document_id = execute_db(
        """INSERT INTO patient_document
           (session_id, original_filename, stored_filename, content_type, size_bytes,
            extracted_text_enc, extracted_fields_enc)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (session_id, (file.filename or "document")[:255], stored_filename, file.content_type, len(contents),
         cb.encrypt_text(extracted_text[:5000]) if extracted_text else None,
         cb.encrypt_text(json.dumps(extracted_fields)) if extracted_fields else None)
    )
    if extracted_fields:
        _merge_document_fields_into_session(session_id, extracted_fields)

    return {
        "document_id": document_id, "filename": file.filename, "size_bytes": len(contents),
        "extracted_fields": extracted_fields,
    }


@app.get("/api/chatbot/documents/session/{session_id}")
def list_session_documents(session_id: str):
    """List documents attached so far to a session -- used by the chat
    widget to show what's already been attached."""
    return query_db(
        """SELECT document_id, original_filename, content_type, size_bytes, uploaded_at
           FROM patient_document WHERE session_id = %s ORDER BY uploaded_at DESC""",
        (session_id,)
    )


@app.get("/api/chatbot/documents/{document_id}/download")
def download_patient_document(document_id: int, user: Optional[dict] = Depends(get_current_user)):
    """Serve an attached document -- Admin/Doctor only (PHI)."""
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    rows = query_db("SELECT * FROM patient_document WHERE document_id = %s", (document_id,))
    if not rows:
        raise HTTPException(status_code=404, detail="Document not found")
    doc = rows[0]
    path = os.path.join(UPLOAD_DIR, doc["stored_filename"])
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File missing on server")
    return FileResponse(path, filename=doc["original_filename"], media_type=doc["content_type"] or "application/octet-stream")
