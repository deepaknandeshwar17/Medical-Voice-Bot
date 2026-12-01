"""Shared pytest fixtures.

Path setup mirrors every script in backend/scripts/ (sys.path.insert so `app.*`
imports resolve regardless of which directory pytest is invoked from).

None of these fixtures touch Sarvam or Anthropic — Tier 0/1 and the tools/db
layer are pure-local (embeddings + SQLite), and anything that would call an
LLM is mocked in test_pipeline.py. The whole suite is free and fast to run
repeatedly; nothing here spends API budget.
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

SCHEMA = """
CREATE TABLE doctors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    specialty TEXT NOT NULL,
    available_days TEXT NOT NULL
);

CREATE TABLE slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doctor_id INTEGER NOT NULL REFERENCES doctors(id),
    date TEXT NOT NULL,
    time TEXT NOT NULL,
    is_booked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doctor_id INTEGER NOT NULL REFERENCES doctors(id),
    date TEXT NOT NULL,
    time TEXT NOT NULL,
    patient_name TEXT NOT NULL,
    patient_phone TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'confirmed',
    notes TEXT
);

CREATE TABLE refill_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_name TEXT NOT NULL,
    medicine_name TEXT NOT NULL,
    doctor_name TEXT,
    status TEXT NOT NULL DEFAULT 'pending review',
    created_at TEXT NOT NULL
);
"""

# Fixed dates, not "today + N" — keeps tests deterministic regardless of when they run.
TEST_DATE_A = "2099-01-05"  # a Monday, far enough in the future to never collide with real data
TEST_DATE_B = "2099-01-06"  # the following Tuesday


@pytest.fixture
def test_db(tmp_path, monkeypatch):
    """An isolated SQLite file, seeded with 2 doctors and a handful of open slots.
    Monkeypatches app.services.db.DB_PATH so every db.py function under test hits
    this file instead of the real clinic.db — auto-reverts after the test."""
    from app.services import db

    db_path = tmp_path / "test_clinic.db"
    monkeypatch.setattr(db, "DB_PATH", db_path)

    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)

    cur = conn.execute(
        "INSERT INTO doctors (name, specialty, available_days) VALUES (?, ?, ?)",
        ("Dr. Test Ortho", "Orthopedics", json.dumps(["Monday", "Tuesday"])),
    )
    ortho_id = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO doctors (name, specialty, available_days) VALUES (?, ?, ?)",
        ("Dr. Test General", "General Medicine", json.dumps(["Monday", "Tuesday"])),
    )
    general_id = cur.lastrowid

    for doctor_id in (ortho_id, general_id):
        for d in (TEST_DATE_A, TEST_DATE_B):
            for t in ("09:00", "10:00"):
                conn.execute(
                    "INSERT INTO slots (doctor_id, date, time, is_booked) VALUES (?, ?, ?, 0)",
                    (doctor_id, d, t),
                )
    conn.commit()
    conn.close()

    return {"ortho_id": ortho_id, "general_id": general_id}
