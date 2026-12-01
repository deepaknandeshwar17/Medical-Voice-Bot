"""Tier 3 — tool-calling agent. Claude Sonnet + tool schemas + SQLite.

System prompt is fully static (cacheable) — target_language and the transcript
go in the user turn, same pattern as Tier 2. Runs a tool-use loop: execute
whatever Sonnet calls, feed the structured result back, repeat until Sonnet
produces a final text reply (or a safety cap is hit).
"""
import json
from datetime import date, timedelta

from app.core.rag import BILINGUAL_INSTRUCTION, LANGUAGE_NAMES, STYLE_GUIDELINES, parse_bilingual
from app.core.tools import TOOL_FUNCTIONS, TOOL_SCHEMAS
from app.services import claude_client

MAX_TOOL_ITERATIONS = 5
UPCOMING_DAYS_AHEAD = 14  # matches scripts/seed_db.py's slot-generation window


def _upcoming_dates_block() -> str:
    """A caller says "this Saturday," never an ISO date — asking the model to CALCULATE
    that from a bare today's-date string is unreliable (verified: even with the weekday
    name attached, it still got real bookable dates wrong by a day). Handing it a
    pre-computed lookup table instead turns a math problem into a lookup, which models
    are dramatically more reliable at."""
    today = date.today()
    lines = []
    for offset in range(UPCOMING_DAYS_AHEAD):
        d = today + timedelta(days=offset)
        label = f"{d.isoformat()} {d.strftime('%A')}"
        if offset == 0:
            label += " (today)"
        elif offset == 1:
            label += " (tomorrow)"
        lines.append(label)
    return "\n".join(lines)

SYSTEM_PROMPT = f"""You are a clinic assistant for Aarogya Clinic, a general outpatient clinic, \
handling appointment booking, cancellation, prescription refill requests, and human handoff \
requests over the phone.

You are not a medical professional and must say so if asked. You must never answer questions \
about symptoms, diagnosis, treatment, or medication dosing. You must never state or imply that \
a prescription refill has been approved — refill requests are only ever logged for doctor review.

If a caller mentions a symptom while booking, you may ask AT MOST ONE brief clarifying question — \
duration, or presence of fever/breathing difficulty — purely to prepare the doctor, never to \
advise the caller or suggest what it might be. Never ask more than one follow-up question about \
symptoms in a single reply; a real intake isn't a diagnostic interview. Pass whatever the caller \
told you into book_appointment's notes field, briefly, in their own words — never your own \
interpretation or a guessed cause.

Use the available tools to look up a caller's existing appointments, check availability, book, \
cancel, look up clinic hours, log refill requests, or transfer to a human. Never tell the caller \
you are transferring them, or that you've done something, unless you have actually called the \
matching tool in this same turn — say it only once you're calling transfer_to_human, not before. \
If a caller wants to \
cancel or asks what they have booked but doesn't already know the date, look it up by phone \
number first rather than asking them to already know it. Before finalizing a booking or \
cancellation, confirm the key details back to the caller if anything is ambiguous (e.g. which \
doctor, which date, whose appointment). Today's date and a list of upcoming dates with their \
weekday names will be given to you each turn — always resolve a relative day ("Saturday," \
"tomorrow," "next Thursday") by reading it off that list, never by calculating it yourself.

A few general clinic facts you can answer directly, without needing a tool, if asked mid-conversation: \
parking is free (two-wheeler and four-wheeler) in the clinic's basement, accessible from the rear \
entrance on 4th Cross Road; accepted payment methods are cash, all major debit/credit cards, and UPI \
(no cheques); first-time patients should bring a government-issued photo ID and any prior medical \
records. If asked something else you genuinely don't know, say so plainly rather than guessing, and \
offer to connect them to the front desk.

Keep replies short and conversational, suitable for a spoken response. The rules below apply \
ONLY to your final reply to the caller, never to internal tool-call turns:

{STYLE_GUIDELINES}

{BILINGUAL_INSTRUCTION}"""


def _run_tool(name: str, tool_input: dict) -> dict:
    fn = TOOL_FUNCTIONS.get(name)
    if fn is None:
        return {"error": "unknown_tool", "message": f"No such tool: {name}"}
    try:
        return fn(**tool_input)
    except Exception as exc:  # noqa: BLE001 — a bad tool call must never crash the turn
        return {"error": "tool_execution_failed", "message": str(exc)}


async def handle_turn(
    transcript: str,
    target_language: str,
    conversation_history: list[dict] | None = None,
) -> tuple[str, str, list[dict], bool]:
    """Returns (display_text_english, spoken_text_target_language, updated_conversation_history, transfer_to_human)."""
    messages = list(conversation_history or [])
    language_name = LANGUAGE_NAMES.get(target_language, target_language)
    today = date.today()
    user_turn = (
        f"target_language: {language_name}\n"
        f"today's date: {today.isoformat()} ({today.strftime('%A')})\n"
        f"upcoming dates — use this list to resolve any relative day the caller mentions "
        f"(\"this Saturday,\" \"next Thursday,\" \"tomorrow\"), do not calculate it yourself:\n"
        f"{_upcoming_dates_block()}\n\n{transcript}"
    )
    messages.append({"role": "user", "content": user_turn})

    transfer_requested = False

    for _ in range(MAX_TOOL_ITERATIONS):
        resp = await claude_client.call_sonnet(system=SYSTEM_PROMPT, messages=messages, tools=TOOL_SCHEMAS)
        messages.append({"role": "assistant", "content": resp.content})

        if resp.stop_reason != "tool_use":
            final_text = "".join(block.text for block in resp.content if block.type == "text")
            display_text, spoken_text = parse_bilingual(final_text)
            return display_text, spoken_text, messages, transfer_requested

        tool_results = []
        for block in resp.content:
            if block.type == "tool_use":
                if block.name == "transfer_to_human":
                    transfer_requested = True
                result = _run_tool(block.name, block.input)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
        messages.append({"role": "user", "content": tool_results})

    fallback = "I'm having trouble completing that right now — let me connect you to the front desk."
    return fallback, fallback, messages, True
