# Emergency Hospital Resource and Bed Management System - ER Diagram

This document contains the Entity-Relationship (ER) diagram for the hospital management database.

## ER Diagram (Mermaid)

```mermaid
erDiagram
    HOSPITAL {
        int hospital_id PK
        string name
        string location
        string contact_no
    }

    PATIENT {
        int patient_id PK
        string name
        int age
        string gender
        string emergency_level
    }

    DOCTOR {
        int doctor_id PK
        string name
        string specialization
        string availability_status
    }

    WARD {
        int ward_id PK
        string ward_type
        int capacity
        int hospital_id FK
    }

    BED {
        int bed_id PK
        string bed_type
        string status
        int ward_id FK
    }

    ADMISSION {
        int admission_id PK
        date admission_date
        date discharge_date
        string status
        int patient_id FK
        int doctor_id FK
        int bed_id FK
    }

    RESOURCE {
        int resource_id PK
        string resource_name
    }

    INVENTORY {
        int inventory_id PK
        int quantity
        int threshold_level
        int hospital_id FK
        int resource_id FK
    }

    NOTIFICATION {
        int notification_id PK
        string message
        string type
        boolean is_read
        datetime created_at
    }

    HOSPITAL ||--o{ WARD : "contains"
    WARD ||--o{ BED : "has"
    HOSPITAL ||--o{ INVENTORY : "manages"
    RESOURCE ||--o{ INVENTORY : "stored as"
    PATIENT ||--o{ ADMISSION : "receives"
    DOCTOR ||--o{ ADMISSION : "manages"
    BED ||--o{ ADMISSION : "assigned to"
```

## Table Descriptions

- **HOSPITAL**: Stores basic information about the hospital facilities.
- **PATIENT**: Contains personal and medical priority details of patients.
- **DOCTOR**: Information about medical staff, their specializations, and current availability.
- **WARD**: Represents different sections of the hospital (e.g., ICU, General, Emergency).
- **BED**: Specific beds within wards and their current occupancy status.
- **ADMISSION**: Tracks patient stays, assigning them a doctor and a bed.
- **RESOURCE**: Definitions of medical supplies (e.g., Oxygen, Ventilators).
- **INVENTORY**: Tracks the quantities of resources available at specific hospitals.
- **NOTIFICATION**: Automated alerts for low stock or system events.
