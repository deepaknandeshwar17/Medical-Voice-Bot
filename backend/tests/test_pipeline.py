"""Tier routing logic in backend/app/core/pipeline.py.

Tier 0/1 checks are pure-local (safety.py / intent_cache.py — no LLM), so those
run for real. Tier 2 (rag.answer) and Tier 3 (agent.handle_turn) are monkeypatched
with fast stubs here — this suite is about verifying ROUTING decisions, not
re-testing Haiku/Sonnet's output quality (that's covered by manual/adversarial
testing in docs/ENGINEERING_LOG.md). Keeping the whole suite free to run.

Async pipeline functions are driven via asyncio.run() in plain sync test
functions to avoid adding a pytest-asyncio dependency for a handful of tests.
"""
import asyncio
import sqlite3

import pytest

from app.core import pipeline
from app.services import db


async def _fake_rag_answer(transcript, target_language, history=None):
    return "stub display text", "stub spoken text", (history or []) + [{"role": "user", "content": transcript}]


async def _fake_agent_handle_turn(transcript, target_language, history=None):
    return "stub display text", "stub spoken text", (history or []) + [{"role": "user", "content": transcript}], False


async def _fake_synthesize(text, target_language_code="en-IN"):
    return b"RIFF\x00\x00\x00\x00WAVEfmt "


@pytest.fixture(autouse=True)
def mock_llm_and_tts(tmp_path, monkeypatch):
    """Applied to every test in this file — Tier 2/3/TTS never make a real API call here,
    and conversation-state persistence (pipeline._warm/_persist_conversation_state) hits
    an isolated temp DB instead of the real clinic.db."""
    monkeypatch.setattr(pipeline.rag, "answer", _fake_rag_answer)
    monkeypatch.setattr(pipeline.agent, "handle_turn", _fake_agent_handle_turn)
    monkeypatch.setattr(pipeline.sarvam_client, "synthesize", _fake_synthesize)

    db_path = tmp_path / "test_pipeline.db"
    monkeypatch.setattr(db, "DB_PATH", db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE conversation_state (
            conversation_id TEXT PRIMARY KEY,
            agent_history TEXT NOT NULL DEFAULT '[]',
            rag_history TEXT NOT NULL DEFAULT '[]',
            last_invited_action INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


@pytest.mark.parametrize(
    "transcript,expected_intent",
    [
        # regression test — docs/ENGINEERING_LOG.md #23: these previously matched
        # services_offered purely on embedding similarity, but that intent's canned
        # reply has no pricing in it, giving the caller a non-answer to a price question.
        ("Can you list all the services and their prices?", None),
        ("How much do your services cost?", None),
        ("What services do you offer?", "services_offered"),  # must still work normally
    ],
)
def test_check_intent_lets_price_questions_fall_through(transcript, expected_intent):
    result = pipeline._check_intent(transcript)
    got = result["intent_id"] if result else None
    assert got == expected_intent, f"{transcript!r} -> expected {expected_intent}, got {got}"


@pytest.mark.parametrize(
    "transcript,expected",
    [
        ("sure, go ahead", True),   # regression test — docs/ENGINEERING_LOG.md #20
        ("sure", True),
        ("yeah okay", True),
        ("please do", True),
        ("yes please", True),
        ("no thanks", False),
        ("i have a cough", False),
        ("nope", False),
    ],
)
def test_is_affirmative(transcript, expected):
    assert pipeline._is_affirmative(transcript) == expected


@pytest.mark.parametrize(
    "transcript,expected",
    [
        ("I want to book an appointment", True),
        ("can you cancel my appointment", True),
        ("I need a prescription refill", True),
        ("transfer me to the front desk", True),
        ("what are your clinic hours", False),
        ("does dr ravi see patients on saturday", False),
    ],
)
def test_looks_like_action(transcript, expected):
    assert pipeline._looks_like_action(transcript) == expected


def test_reply_invites_action_detects_invitation():
    assert pipeline._reply_invites_action("Would you like to book an appointment?") is True
    assert pipeline._reply_invites_action("Our clinic is open 9 to 7.") is False


def test_empty_transcript_short_circuits_to_noop():
    result = asyncio.run(pipeline.run_text_turn("   ", "en", "test-noop-1"))
    assert result["tier"] == "noop"
    assert result["latency_ms"]["llm"] == 0
    assert result["latency_ms"]["tts"] == 0


def test_routes_to_tier0_on_emergency():
    result = asyncio.run(pipeline.run_text_turn("I am having severe chest pain", "en", "test-tier0-1"))
    assert result["tier"] == "0"
    assert result["transfer_to_human"] is True


def test_routes_to_tier1_on_greeting():
    result = asyncio.run(pipeline.run_text_turn("hello", "en", "test-tier1-1"))
    assert result["tier"] == "1"


def test_routes_to_tier2_for_faq_question():
    result = asyncio.run(pipeline.run_text_turn("does dr ravi see patients on saturday", "en", "test-tier2-1"))
    assert result["tier"] == "2"
    assert result["reply_text"] == "stub display text"


def test_routes_to_tier3_for_action_keyword():
    result = asyncio.run(pipeline.run_text_turn("I want to book an appointment", "en", "test-tier3-1"))
    assert result["tier"] == "3"


def test_tier3_stays_sticky_after_first_engagement():
    """docs/ENGINEERING_LOG.md #9 — once Tier 3 is engaged, a follow-up with no action
    keyword ("at 10, name is X") must still route to Tier 3, not fall back to Tier 2."""
    conv_id = "test-sticky-1"
    first = asyncio.run(pipeline.run_text_turn("I want to book an appointment", "en", conv_id))
    assert first["tier"] == "3"

    second = asyncio.run(pipeline.run_text_turn("at 10am, my name is Test User", "en", conv_id))
    assert second["tier"] == "3"


def test_bare_yes_after_invitation_routes_to_tier3():
    """docs/ENGINEERING_LOG.md #16 — a bare "yes" answering "would you like to book?"
    must route to Tier 3, even though "yes" alone has no action keyword."""
    conv_id = "test-invite-yes-1"
    pipeline._last_invited_action[conv_id] = True
    try:
        result = asyncio.run(pipeline.run_text_turn("yes", "en", conv_id))
        assert result["tier"] == "3"
    finally:
        pipeline._last_invited_action.pop(conv_id, None)


def test_reset_conversation_clears_all_state():
    conv_id = "test-reset-1"
    pipeline._conversations[conv_id] = [{"role": "user", "content": "x"}]
    pipeline._rag_histories[conv_id] = [{"role": "user", "content": "x"}]
    pipeline._last_invited_action[conv_id] = True

    pipeline.reset_conversation(conv_id)

    assert conv_id not in pipeline._conversations
    assert conv_id not in pipeline._rag_histories
    assert conv_id not in pipeline._last_invited_action
    assert db.load_conversation_state(conv_id) is None


def test_conversation_state_survives_simulated_restart():
    """docs/ENGINEERING_LOG.md #24 — the in-memory dicts are wiped on every real server
    restart even though the browser keeps the same conversation_id; this must reload
    from SQLite on a cache miss instead of starting blind."""
    conv_id = "test-restart-1"

    result1 = asyncio.run(pipeline.run_text_turn("I want to book an appointment", "en", conv_id))
    assert result1["tier"] == "3"
    assert conv_id in pipeline._conversations

    # simulate a real restart: wipe every in-memory dict, exactly what a fresh process has
    pipeline._conversations.clear()
    pipeline._rag_histories.clear()
    pipeline._last_invited_action.clear()
    assert conv_id not in pipeline._conversations

    # a follow-up on the same conversation_id must still route to Tier 3 (sticky),
    # which is only possible if the history reloaded from SQLite, not memory
    result2 = asyncio.run(pipeline.run_text_turn("at 10am, my name is Test User", "en", conv_id))
    assert result2["tier"] == "3"
