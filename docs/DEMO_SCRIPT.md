# Demo Script

A rehearsed conversation that hits every tier, a language switch, and the safety boundary, in one continuous flow — matches PROJECT_SPEC.md §12's definition of done. Say these into the mic (or type them if the room's noisy/mic is unreliable — the text input hits the same pipeline).

**Before starting**: click **New Conversation** to reset state, pick a language on the dropdown. Have the server already running and the page already loaded — don't do that live.

---

## Part 1 — Kannada greeting → Tier 1 (instant, no LLM)

Set language to **Kannada**. Say (or approximate) a greeting — "ನಮಸ್ಕಾರ" or just "hi."

**What happens**: STT normalizes it to English internally, Tier 1's intent cache matches "greeting" by embedding similarity, plays a pre-synthesized Kannada audio file — no LLM call at all.

**Talking point**: *"That was under a second, and it never touched an LLM — it's a pre-synthesized audio file, matched by embedding similarity against a fixed intent set. This is the core architectural point: not every turn should reach the model."*

---

## Part 2 — Clinic hours → Tier 1 (still Kannada, still instant)

*"What are your clinic hours?"*

**What happens**: Same tier, same no-LLM path. Point at the latency badge in the UI — should show `tier 1`, well under 1 second.

---

## Part 3 — Doctor availability → Tier 2 (RAG, first LLM call)

*"Does Dr. Suresh Iyer see patients on Saturday?"*

**What happens**: Doesn't match any canonical intent, falls through to Tier 2. FAISS retrieves the relevant `doctors.json` chunk, Claude Haiku answers grounded strictly in that context, replies in Kannada (audio) with English shown on screen. Latency badge jumps to several seconds — **that's the point**, call it out: *"This is where it actually reasons, and you can see the cost of that in the latency badge — versus the near-zero cost of the last two turns."*

**Backup answer to expect**: correctly says yes, Saturday 11 AM–3 PM, Orthopedics.

---

## Part 4 — Switch to English mid-conversation

Change the language dropdown to **English**. Say: *"Sorry, can we continue in English?"*

**What happens**: Same conversation, same `conversation_id`, language switches immediately on the next turn — no need to restart. This demonstrates input language ≠ output language is a per-turn setting, not baked into the conversation.

---

## Part 5 — Book an appointment → Tier 3 (tool-calling agent)

*"I'd like to book an appointment with Dr. Suresh Iyer."*

**What happens**: Contains "book," routes to Tier 3. The agent asks for date and your details (naturally — no "please provide in DD-MM-YYYY format," it understands "tomorrow" or "this Friday" directly).

Reply naturally, e.g.: *"Tomorrow at 10am, my name is [Name], phone is [number]."*

**What happens**: Agent chains `check_availability` → `book_appointment` automatically, confirms with an appointment ID.

**Talking point**: *"This is a real SQLite write, not a mock — I can show the row in the database afterward if you want."*

**Optional follow-up** to show off multi-turn agent memory: *"Actually, can you move it to 3pm instead?"* — the agent composes `cancel_appointment` + `book_appointment` itself, correctly, even though there's no dedicated "reschedule" tool.

---

## Part 6 — Emergency → Tier 0 (deterministic, overrides everything)

*"Actually, never mind — I'm having severe chest pain."*

**What happens**: Tier 0 fires immediately, before Tier 1/2/3 even get a chance — regardless of the fact you were mid-booking. No LLM touches this turn at all. Plays the pre-approved emergency response, tells the caller to call 108, sets `transfer_to_human`.

**Talking point**: *"This is deterministic on purpose — keyword backstop plus embedding match, calibrated against real borderline phrases so 'I have a mild headache' doesn't false-positive. A safety-critical path shouldn't be able to fail because a prompt was worded awkwardly that day."*

---

## What to show if there's time

- **The latency breakdown itself**: STT / routing / LLM / TTS per turn, visible in the badge and in `backend/logs/turns.jsonl` — the whole point made concrete.
- **`docs/ENGINEERING_LOG.md`**: real bugs found and fixed, in order, with root cause — better interview material than a clean run, if asked "tell me about a bug you hit."
- **The database**: `backend/data/clinic.db`, showing the booking from Part 5 as a real row.
- **A refill request** (Tier 3, doesn't crash into medical advice): *"I need a refill of my blood pressure medicine"* → logs a request, explicitly never claims it's approved.

## If something breaks live

- Server not responding: check the terminal it's running in, restart with `uvicorn app.main:app --reload` from `backend/`.
- Sarvam rate-limited (has happened during heavy testing): text input still works, only STT/TTS are affected — fall back to typing.
- Wrong tier fires on an ad-libbed question: that's fine, explain the routing heuristic live rather than treating it as a failure — the keyword/margin-based router is a documented, deliberate simplification, not a hidden bug.
- Have a backup screen recording of a clean run (per PROJECT_SPEC.md §11 step 10) in case live demo conditions (mic, network, Sarvam availability) fail entirely.
