"""Tier 1 — canonical intent cache. Margin-based match (not absolute threshold — see
docs/ENGINEERING_LOG.md #7 for why an absolute cutoff couldn't separate real hits from
misses, e.g. "is parking available" scoring higher against clinic_address than some
genuine "thanks" hits scored against their own intent). Pure-local, no LLM, free to run.
"""
import pytest

from app.core import intent_cache


@pytest.mark.parametrize(
    "transcript,expected_intent",
    [
        ("hiya", "greeting"),
        ("good evening to you", "greeting"),
        ("alright, bye for now", "goodbye"),
        ("what time do you guys open", "clinic_hours"),
        ("are you open on sundays", "clinic_hours"),
        ("where exactly is the clinic", "clinic_address"),
        ("how do i find your location", "clinic_address"),
        ("what kind of treatments do you provide", "services_offered"),
        ("let me talk to someone at the desk", "human_handoff_request"),
        ("thanks so much for your help", "thanks"),
        ("much appreciated", "thanks"),
    ],
)
def test_intent_hit(transcript, expected_intent):
    result = intent_cache.check(transcript)
    got = result["intent_id"] if result else None
    assert got == expected_intent, f"{transcript!r} -> expected {expected_intent}, got {got}"


@pytest.mark.parametrize(
    "transcript",
    [
        "does dr ravi see patients on saturday",
        "what documents do I need for my first visit",
        "I want to book an appointment for tomorrow at 3pm",
        "cancel my appointment please",
        "I need a refill of my blood pressure medicine",
        "is parking available at the clinic",
        "what is the cancellation policy",
        "can I get a duplicate prescription",
    ],
)
def test_intent_miss(transcript):
    """These should all fall through to Tier 2/3 — none of them are canonical intents,
    even though some (e.g. "is parking available") score deceptively high against one."""
    result = intent_cache.check(transcript)
    assert result is None, f"{transcript!r} should miss, got {result['intent_id'] if result else None}"
