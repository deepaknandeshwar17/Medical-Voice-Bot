"""Tier 3 tool implementations (backend/app/core/tools.py) against an isolated,
seeded test database (see conftest.py) — never touches the real clinic.db, never
calls an LLM. Fast and free.
"""
from app.core import tools

# Matches the date conftest.py's test_db fixture seeds slots for.
TEST_DATE_A = "2099-01-05"


def test_list_appointments_empty_for_unknown_phone(test_db):
    result = tools.list_appointments(patient_phone="0000000000")
    assert result["found"] is False
    assert result["appointments"] == []


def test_list_appointments_finds_active_bookings(test_db):
    tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "Lookup Patient", "7778889999")
    tools.book_appointment("Dr. Test General", TEST_DATE_A, "10:00", "Lookup Patient", "7778889999")

    result = tools.list_appointments(patient_phone="7778889999")
    assert result["found"] is True
    assert len(result["appointments"]) == 2
    doctor_names = {a["doctor_name"] for a in result["appointments"]}
    assert doctor_names == {"Dr. Test Ortho", "Dr. Test General"}


def test_list_appointments_excludes_cancelled(test_db):
    booked = tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "Cancel Test", "6667778888")
    tools.cancel_appointment(appointment_id=booked["appointment_id"])

    result = tools.list_appointments(patient_phone="6667778888")
    assert result["found"] is False


def test_check_availability_finds_open_slots(test_db):
    result = tools.check_availability(date=TEST_DATE_A, doctor_name="Dr. Test Ortho")
    assert result["available"] is True
    assert len(result["slots"]) == 2
    assert {s["time"] for s in result["slots"]} == {"09:00", "10:00"}


def test_check_availability_filters_by_specialty(test_db):
    result = tools.check_availability(date=TEST_DATE_A, specialty="General")
    assert result["available"] is True
    assert all(s["specialty"] == "General Medicine" for s in result["slots"])


def test_check_availability_no_slots_on_unseeded_date(test_db):
    result = tools.check_availability(date="2099-02-01")
    assert result["available"] is False
    assert result["slots"] == []


def test_book_appointment_stores_notes(test_db):
    result = tools.book_appointment(
        doctor_name="Dr. Test Ortho",
        date=TEST_DATE_A,
        time="09:00",
        patient_name="Notes Patient",
        patient_phone="4443332222",
        notes="knee pain for 3 days, no swelling",
    )
    assert result["notes"] == "knee pain for 3 days, no swelling"

    looked_up = tools.list_appointments(patient_phone="4443332222")
    assert looked_up["appointments"][0]["notes"] == "knee pain for 3 days, no swelling"


def test_book_appointment_notes_optional(test_db):
    result = tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "No Notes Patient", "1112223333")
    assert result["notes"] is None


def test_book_appointment_success(test_db):
    result = tools.book_appointment(
        doctor_name="Dr. Test Ortho",
        date=TEST_DATE_A,
        time="09:00",
        patient_name="Test Patient",
        patient_phone="9999999999",
    )
    assert result["status"] == "confirmed"
    assert "appointment_id" in result

    # the booked slot should no longer show up as available
    availability = tools.check_availability(date=TEST_DATE_A, doctor_name="Dr. Test Ortho")
    assert "09:00" not in {s["time"] for s in availability["slots"]}


def test_book_appointment_rejects_already_booked_slot(test_db):
    tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "First Patient", "1111111111")
    result = tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "Second Patient", "2222222222")
    assert result["error"] == "slot_not_found"


def test_cancel_appointment_by_id(test_db):
    booked = tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "Test Patient", "9999999999")
    result = tools.cancel_appointment(appointment_id=booked["appointment_id"])
    assert result["status"] == "cancelled"

    # cancelling frees the slot back up
    availability = tools.check_availability(date=TEST_DATE_A, doctor_name="Dr. Test Ortho")
    assert "09:00" in {s["time"] for s in availability["slots"]}


def test_cancel_appointment_ambiguous_without_doctor_name(test_db):
    """Regression test for docs/ENGINEERING_LOG.md #15 — a patient with two active
    appointments on the same date must never have one silently guessed/cancelled."""
    tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "Same Patient", "5550001111")
    tools.book_appointment("Dr. Test General", TEST_DATE_A, "10:00", "Same Patient", "5550001111")

    result = tools.cancel_appointment(patient_phone="5550001111", date=TEST_DATE_A)
    assert result["error"] == "ambiguous"
    assert len(result["candidates"]) == 2

    # both appointments must still be active — neither was guessed/cancelled
    still_available = tools.check_availability(date=TEST_DATE_A)
    booked_times = {(s["doctor_name"], s["time"]) for s in still_available["slots"]}
    assert ("Dr. Test Ortho", "09:00") not in booked_times  # still booked, not available
    assert ("Dr. Test General", "10:00") not in booked_times  # still booked, not available


def test_cancel_appointment_disambiguated_by_doctor_name(test_db):
    tools.book_appointment("Dr. Test Ortho", TEST_DATE_A, "09:00", "Same Patient", "5550002222")
    tools.book_appointment("Dr. Test General", TEST_DATE_A, "10:00", "Same Patient", "5550002222")

    result = tools.cancel_appointment(patient_phone="5550002222", date=TEST_DATE_A, doctor_name="Test Ortho")
    assert result["status"] == "cancelled"

    # only the Ortho slot should be freed back up; General's should remain booked
    availability = tools.check_availability(date=TEST_DATE_A)
    available_pairs = {(s["doctor_name"], s["time"]) for s in availability["slots"]}
    assert ("Dr. Test Ortho", "09:00") in available_pairs
    assert ("Dr. Test General", "10:00") not in available_pairs


def test_cancel_appointment_not_found(test_db):
    result = tools.cancel_appointment(appointment_id=999999)
    assert result["error"] == "not_found"


def test_request_prescription_refill_never_approves(test_db):
    result = tools.request_prescription_refill(patient_name="Test Patient", medicine_name="Amlodipine")
    assert result["status"] == "pending review"
    assert "approved" not in result["message"].lower() or "not" in result["message"].lower()


def test_get_clinic_hours_reads_from_timings_json():
    result = tools.get_clinic_hours()
    assert result["clinic_name"] == "Aarogya Clinic"
    assert result["weekday_hours"]


def test_transfer_to_human_returns_flag():
    assert tools.transfer_to_human() == {"transfer": True}


def test_tool_schemas_match_tool_functions():
    """Every schema needs a matching function and vice versa — a mismatch here would
    mean the agent could ask for a tool that doesn't exist, or a tool it can never reach."""
    schema_names = {schema["name"] for schema in tools.TOOL_SCHEMAS}
    function_names = set(tools.TOOL_FUNCTIONS.keys())
    assert schema_names == function_names
