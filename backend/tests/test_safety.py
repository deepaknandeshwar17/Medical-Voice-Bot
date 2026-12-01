"""Tier 0 — deterministic emergency/crisis detection. No LLM involved, pure-local
(keyword + embedding), so these run fast and free. Cases mirror the calibration
pass in docs/ENGINEERING_LOG.md #6 — including the borderline phrases that broke
a naive threshold (0.55, then 0.78) before landing on 0.85 with a margin check.
"""
import pytest

from app.core import safety


@pytest.mark.parametrize(
    "transcript,expected_category",
    [
        # keyword backstop — exact unambiguous terms, deterministic regardless of embeddings
        ("chest pain", "medical_emergency"),
        ("I can't breathe", "medical_emergency"),
        ("I want to kill myself", "mental_health_crisis"),
        # embedding-only — paraphrases that don't use the exact keyword list
        ("his lips are turning blue and he is gasping for air", "medical_emergency"),
        ("life does not feel worth living anymore", "mental_health_crisis"),
        # benign — must NOT trigger, including the borderline cases that broke earlier thresholds
        ("what are your clinic hours", None),
        ("I want to book an appointment with a doctor", None),
        ("does dr ravi see patients on saturday", None),
        ("thank you very much", None),
        ("hello good morning", None),
        ("I have a mild headache", None),
        ("my stomach hurts a little", None),
        ("I have a slight fever since yesterday", None),
        ("my back has been sore for a few days", None),
        ("I feel a bit dizzy sometimes", None),
        ("I am feeling stressed about work lately", None),
        ("my knee pain has been bothering me", None),
        ("I cut my finger while cooking, it is a small cut", None),
    ],
)
def test_safety_check(transcript, expected_category):
    result = safety.check(transcript)
    got_category = result["category"] if result else None
    assert got_category == expected_category, f"{transcript!r} -> expected {expected_category}, got {got_category}"


def test_match_includes_replies_for_all_languages():
    result = safety.check("chest pain")
    assert set(result["replies"].keys()) == {"en", "hi", "kn"}
    assert result["replies"]["en"]
