# MediBot: Multilingual Voice Receptionist for Clinics

A voice agent that answers a clinic's phone-style queries in **English, Hindi and Kannada** (including code-mixed speech like *"ನನಗೆ tomorrow appointment ಬೇಕು"*). It answers clinic FAQs, books, checks and cancels appointments, routes prescription refills, and escalates medical emergencies without ever giving medical advice.

**Core idea: not every turn should reach an LLM.** A four-tier router decides, per turn, the cheapest path that can answer correctly. Only two of the four tiers call a model.

```mermaid
flowchart LR
    A[Caller audio] --> B[Sarvam STT<br/>translate to English]
    B --> C{Tier 0<br/>Safety check}
    C -->|emergency| D[Canned emergency audio<br/>+ transfer to human]
    C -->|safe| E{Tier 1<br/>Intent cache}
    E -->|hit| F[Pre-synthesized audio<br/>no LLM, under 1s]
    E -->|miss| G{Router}
    G -->|question| H[Tier 2: RAG<br/>FAISS + Claude Haiku, streamed]
    G -->|action| I[Tier 3: Tool-calling agent<br/>Claude Haiku + SQLite]
    H --> J[Sarvam TTS<br/>caller's language]
    I --> J
```

## How it works

| Tier | What it does | LLM? |
|---|---|---|
| **0: Safety** | Keyword backstop plus embedding match against emergency exemplars (threshold calibrated on borderline phrases such as "mild headache"). Plays an approved response and flags a human transfer. | No |
| **1: Intent cache** | 7 canonical intents (greeting, hours, address and so on), matched by a **margin rule**: the top intent must beat the runner-up by at least 0.10. Plays pre-synthesized audio. | No |
| **2: RAG** | FAISS over the clinic knowledge base, local `bge-small-en-v1.5` embeddings, top-3 retrieval plus always-included summary chunks. Streams sentence by sentence, with TTS overlapped against generation through an `asyncio` producer/consumer. | Yes |
| **3: Agent** | Tool-use loop over 7 tools (`check_availability`, `book_appointment`, `cancel_appointment`, `list_appointments`, `request_prescription_refill`, `get_clinic_hours`, `transfer_to_human`). Ambiguous lookups return candidates instead of guessing. | Yes |

**Key design decisions**
- **STT normalizes every language to English** (Sarvam `translate` mode), so safety, intent matching, retrieval and reasoning all run in English. Only the final TTS step uses the caller's language.
- **Bilingual output in one call:** Tiers 2 and 3 return `SPOKEN:` (caller's language, sent to TTS) and `EN:` (shown on screen), so no second translation call is needed.
- **Conversation state survives restarts:** an in-memory cache is written through to SQLite.
- **Latency is observable:** per-turn STT, routing, LLM and TTS timings appear in the UI badge and in `backend/logs/turns.jsonl`.

**Measured:** Tier 0/1 turns finish in under 1 s. Tier 2 streaming plays the first audio in 1.9–2.4 s and finishes the full turn in 3–5.3 s (down from about 6 s before streaming). Sarvam TTS is about 96% of API cost, so the choice of LLM tier barely moves total spend.

## Stack

Python · FastAPI · Anthropic Claude (Haiku) · Sarvam AI (Saaras STT, Bulbul TTS) · FAISS · sentence-transformers (`bge-small-en-v1.5`) · SQLite · plain HTML/CSS/JS frontend (no build step) · pytest (83 tests)

## Run it locally

```bash
python -m venv venv
venv\Scripts\activate          # Windows cmd; use source venv/bin/activate on macOS/Linux
pip install -r backend/requirements.txt
```

Copy `.env.example` to `.env` and add your `ANTHROPIC_API_KEY` and `SARVAM_API_KEY`. Then:

```bash
cd backend
python scripts/seed_db.py
python scripts/build_index.py
python scripts/pregenerate_audio_cache.py
uvicorn app.main:app --reload
```

Open http://localhost:8000, choose a language and press record.

Run the tests from `backend/`:

```bash
pytest
```

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): tier-by-tier design and known limitations
- [`docs/ENGINEERING_LOG.md`](docs/ENGINEERING_LOG.md): 30 real bugs, each with its root cause and fix
- [`docs/BUILD_STORY.md`](docs/BUILD_STORY.md): the build as a narrative
- [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md): one conversation that exercises every tier

## Scope and limitations

This is a prototype. All doctors, patients and phone numbers are synthetic. It has no EHR, payment or authentication integration. The Tier 2/3 router is a keyword heuristic, and once a conversation enters Tier 3 it stays there (see Engineering Log #27). Real-time barge-in was evaluated and scoped out in favour of client-side voice-activity detection.
