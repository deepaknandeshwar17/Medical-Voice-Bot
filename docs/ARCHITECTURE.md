# Architecture — Swasthya Voice

This mirrors PROJECT_SPEC.md §3, kept in sync with what's actually built (not the original plan — see the deviations section for where reality diverged from the spec, and why).

## The core idea

Not every turn needs an LLM. A tiered routing system decides, per turn, whether to answer from a pre-cached response, from retrieval-augmented generation, or from a tool-calling agent — and only the last two ever touch an LLM. This is the actual latency/cost-optimization pattern used in production voice agents, not a shortcut taken for the demo.

## Request flow

```
Browser (mic or text) --POST /voice/turn|/voice/text--> FastAPI
                                    |
                    (audio only) Sarvam STT, mode=translate
                    every language -> English text
                                    |
                    TIER 0 — safety.py (deterministic, no LLM)
                    keyword backstop + embedding match vs.
                    emergency/crisis exemplars
                            |
                match ---->| skip everything below, play
                            | pre-synthesized emergency audio
                            v no match
                    TIER 1 — intent_cache.py (no LLM)
                    embedding match vs. canonical intents,
                    MARGIN-based (top vs runner-up), not
                    absolute threshold — see ENGINEERING_LOG #7
                            |
                  hit ----->| skip everything below, play
                            | pre-synthesized intent audio
                            v miss
                    Router: sticky-Tier-3, or action
                    keyword, or "yes" after an invitation?
                       /                              \
                TIER 2 — rag.py                 TIER 3 — agent.py
                FAISS retrieve (+ always         Claude (Haiku) +
                include summary chunks)          6 tool schemas + SQLite
                + Claude Haiku, grounded          tool-use loop, confirms
                only, no tool access              ambiguous details first
                       \                              /
                        v                            v
                    Sarvam TTS (live), Tier 2 streams
                    per-sentence; Tier 0/1 skip this
                    entirely (pre-synthesized)
                                    |
                    transcript + reply_text (English,
                    always) + audio_url(s) + tier +
                    latency_ms -> frontend
```

## Request flow (diagram)

```mermaid
flowchart TD
    A[Browser: mic or text] -->|POST /voice/turn or /voice/text| B[FastAPI]
    B --> C{Audio input?}
    C -->|yes| D[Sarvam STT<br/>mode=translate<br/>any language to English]
    C -->|no| E
    D --> E[TIER 0 — safety.py<br/>no LLM<br/>keyword backstop + embedding<br/>vs emergency/crisis exemplars]
    E -->|match| F[Pre-synthesized emergency audio<br/>transfer_to_human]
    E -->|no match| G[TIER 1 — intent_cache.py<br/>no LLM<br/>margin-based embedding match]
    G -->|hit| H[Pre-synthesized intent audio]
    G -->|miss| I{Router:<br/>sticky-Tier-3? action keyword?<br/>'yes' after invitation?}
    I -->|Q&A| J[TIER 2 — rag.py<br/>FAISS retrieve + summary chunks<br/>Claude Haiku, grounded, no tools]
    I -->|action| K[TIER 3 — agent.py<br/>Claude Haiku + 7 tools + SQLite<br/>tool-use loop, confirms ambiguity]
    J --> L[Sarvam TTS<br/>live, streamed per-sentence]
    K --> M[Sarvam TTS<br/>live, non-streaming]
    F --> N[Frontend:<br/>transcript + reply_text EN<br/>+ audio_url + tier + latency_ms]
    H --> N
    L --> N
    M --> N
```

## Tier detail

### Tier 0 — `core/safety.py`
Runs on every turn, before anything else, on the English-normalized transcript. Detects medical emergencies and mental health crisis indicators via a keyword backstop (deterministic, catches unambiguous terms like "chest pain" or "can't breathe" regardless of embedding quality) plus embedding similarity against exemplar phrases (catches paraphrases that don't use the exact keywords). Threshold is 0.85, calibrated against real borderline phrases — see `docs/ENGINEERING_LOG.md` #6 for why a naive threshold (0.55, then 0.78) initially misfired on things like "I have a mild headache." On match: no LLM call, ever. Plays a pre-approved canned response and flags `transfer_to_human`.

### Tier 1 — `core/intent_cache.py`
A fixed set of 7 canonical intents (greeting, goodbye, clinic hours, clinic address, services offered, human handoff, thanks) from `data/canonical_intents.json`, each with example phrases and per-language canned replies. Matching is **margin-based**, not an absolute similarity cutoff — the top-matching intent must beat the runner-up by a real gap (≥0.10) on top of an absolute floor (≥0.75). An absolute-only threshold couldn't separate real hits from misses here (e.g. "is parking available" scored higher against `clinic_address` than some genuine "thanks" hits scored against their own intent) — see `ENGINEERING_LOG.md` #7. On hit: plays pre-synthesized audio (built once by `scripts/pregenerate_audio_cache.py`), no LLM, no live TTS.

### Tier 2 — `core/rag.py`
FAISS flat index (`services/vector_store.py`) over `data/clinic_kb/`, embedded locally with `bge-small-en-v1.5` (no network round-trip, English-only is fine since STT already normalizes everything). Retrieves top-3 chunks, **plus always includes any chunk tagged `is_summary`** regardless of where it ranks — doctors and services each also get one consolidated "list everything" chunk in the index, because relying on that chunk to win a top-3 embedding contest turned out fragile (worked for doctors, failed for services — see `ENGINEERING_LOG.md` #19/#20). Answers strictly from retrieved context; explicitly instructed to share partial matches rather than claim zero knowledge when it has *something* relevant (#18), and to never guess beyond what's retrieved. Carries its own conversation history (last 5 Q&A pairs, plain text) — it didn't originally (#16), which caused a real "yes" dead-end bug. No tool access, ever — Tier 2 only answers questions, it never takes an action.

**Streaming**: Tier 2 replies stream sentence-by-sentence — Claude's output is consumed incrementally, each completed sentence's TTS call fires as a background `asyncio` task (not awaited inline), and a separate consumer drains completed audio in order as it becomes ready. This genuinely overlaps LLM generation and TTS synthesis instead of serializing them; the first implementation attempt didn't (see `ENGINEERING_LOG.md` #17), and total time was *worse* than not streaming at all until fixed. Tier 0/1/3 don't stream — 0/1 are already sub-second with no LLM, and 3's latency is dominated by sequential tool round-trips that streaming can't shorten.

### Tier 3 — `core/agent.py` + `core/tools.py`
7 tools (`list_appointments`, `check_availability`, `book_appointment`, `cancel_appointment`, `get_clinic_hours`, `request_prescription_refill`, `transfer_to_human`), each a Python function in `tools.py` plus a matching Claude tool-use schema. `list_appointments` looks up a caller's active bookings by phone number — added after the original 6, since `cancel_appointment` originally required already knowing the appointment's date, with no way to look it up if you'd forgotten it. The agent is instructed to call `list_appointments` first whenever a caller wants to cancel/check but doesn't already know the date. The model runs a full tool-use loop (call → execute → feed result back → repeat, capped at 5 iterations) before producing a final spoken reply. `cancel_appointment` refuses to silently guess when a patient has multiple active appointments matching a lookup — it returns a structured "ambiguous, here are the candidates" result instead (`ENGINEERING_LOG.md` #15), which the agent is instructed to surface as a clarifying question. Once a conversation engages Tier 3, it stays sticky for that conversation (a follow-up like "at 10, name is X" has no action keyword but must continue the flow, not fall back to stateless Tier 2 — #9). When a conversation transitions from Tier 2 into Tier 3 for the first time, the agent is seeded with the recent Tier 2 exchange instead of starting blind.

**Pre-visit intake**: `book_appointment` accepts an optional `notes` field. If a caller mentions a symptom while booking, the agent may ask *at most one* brief clarifying question (duration, or fever/breathing difficulty) — purely to prepare the doctor, never to advise the caller or suggest a cause — and passes whatever the caller says, in their own words, into `notes`. This is deliberately scoped tight to stay on the safe side of the medical-advice boundary: no diagnosis, no self-care suggestion, no "you should take X," ever — the only output of this behavior is an administrative note, same as what a real front-desk intake conversation collects.

## Bilingual output (English display, target-language speech)

STT normalizes every language to English internally (`mode=translate`), so the pipeline only ever reasons in English regardless of what language the caller spoke. Only the final TTS step needs the target language. For the *reply*, Tier 2 and Tier 3 both produce two versions in one model call instead of a second translation call:

```
SPOKEN: <fluent reply in target_language — spoken aloud, always comes first>
EN: <the same reply in English — for on-screen display only>
```

`SPOKEN` is deliberately first so a streaming caller doesn't have to wait for the (audio-irrelevant) English section to finish generating before starting TTS. Parsing this format needed a specific guard: `"EN:"` is literally the last three characters of `"SPOKEN:"` — if the model ever repeats the `SPOKEN:` label (an observed Haiku reliability quirk), a naive search for `"EN:"` matches inside that second label and truncates the reply mid-word. Fixed with a negative lookbehind (`ENGINEERING_LOG.md` #16/#17).

Style rules shared by both tiers (`rag.STYLE_GUIDELINES`): no prices/fees unless asked, dates spoken naturally (never "please provide in DD-MM-YYYY format" — that's an internal tool-schema requirement, not something to say out loud), and — enabled directly by having two separate outputs — numbered/bulleted lists are banned in `SPOKEN` (a TTS engine reads "1." as a literal digit) but allowed in `EN`, since that's only ever read on screen.

## Safety boundary

Enforced in two independent places that cover different failure modes: Tier 0 catches acute emergencies *before any LLM runs at all* (deterministic, can't fail from a badly-worded prompt); the Tier 2/3 system prompts separately instruct the model to never answer symptom/diagnosis/treatment/dosing questions and never claim a prescription refill is approved, for everything that reaches an LLM at all. Tested directly against adversarial medical-advice probes (mild headache, drug interactions) — held correctly (`ENGINEERING_LOG.md`).

## Key files

| Layer | File |
|---|---|
| Orchestration | `app/core/pipeline.py` — routing decision, latency logging, streaming vs. non-streaming entry points |
| Tiers | `app/core/{safety,intent_cache,rag,agent,tools}.py` |
| External services | `app/services/{sarvam_client,claude_client,embeddings,vector_store,db}.py` |
| API | `app/api/{routes_voice,routes_admin}.py`, `app/main.py` |
| Data | `data/clinic_kb/`, `data/canonical_intents.json`, `data/safety_exemplars.json`, `data/clinic.db` (generated) |
| Build-time scripts | `scripts/{seed_db,build_index,pregenerate_audio_cache}.py` |
| Frontend | `frontend/{index.html,style.css,script.js}` — plain HTML/CSS/JS, no build step, `StaticFiles`-served from the same FastAPI process |
| Tests | `backend/tests/` — pytest, all free to run (Tier 0/1/tools are pure-local; Tier 2/3/TTS are mocked in routing tests) |
| Debugging history | `docs/ENGINEERING_LOG.md` — every real bug found, root cause, and fix, in order |

## Deviations from the original spec

- **Frontend**: React+Vite was the original plan; built as plain HTML/CSS/JS instead (no build step, single FastAPI process) — see PROJECT_SPEC.md §2's own updated note.
- **Tier 3 model**: spec called for Sonnet ("stronger, more reliable tool-calling"). Tested Haiku vs. Sonnet head-to-head on the actual 6-tool set, found parity including multi-tool sequencing, switched to Haiku for cost (`ENGINEERING_LOG.md`, PROJECT_SPEC.md §2 table).
- **Streaming**: not in the original spec at all — added afterward as a latency optimization for Tier 2, once real usage showed 5-9 second turns.
- **Tier 2/3 conversation memory, bilingual output split, summary-chunk retrieval**: none of these were in the original design; all three came directly out of debugging real conversations, documented in `ENGINEERING_LOG.md`.

## Known limitations (honest, not hidden)

- Tier 2/3 routing is a keyword heuristic, not a learned classifier — documented as a deliberate demo-scope simplification.
- Sticky-Tier-3 (once a conversation engages Tier 3, it stays there) never un-sticks after a decline/cancel, and Tier 3 has no fallback to Tier 2's retrieval — so a pure FAQ question asked mid-flow or right after declining a booking gets routed to Tier 3 and answered without grounding, instead of falling through to Tier 2. Found via real conversation testing, diagnosed, deliberately deferred rather than risking a core-routing change under time pressure — see `ENGINEERING_LOG.md` #27.
- Conversation state (`_conversations`, `_rag_histories`, `_last_invited_action` in `pipeline.py`) is an in-memory cache backed by SQLite (`conversation_state` table) — fast in the common case, and now survives a server restart: on a cache miss for a given `conversation_id`, the last-persisted state is loaded back in (`ENGINEERING_LOG.md`). This was originally in-memory-only and genuinely lost on restart; fixed after real restart-heavy testing made the gap obvious.
- No authentication, no real EHR/payment/insurance integration — explicitly out of scope per PROJECT_SPEC.md §2.
- True real-time streaming (barge-in, partial transcripts while the caller is still speaking) was investigated and confirmed technically feasible with Sarvam's websocket APIs, but scoped out given the added complexity of barge-in across a 4-tier tool-calling system — see the "hands-free" client-side VAD implementation instead, which gets most of the UX benefit without a backend rearchitecture.
