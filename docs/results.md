# Assignment verification

The initial Pytest suite submitted turns through FastAPI, processed them through a checkpointed LangGraph worker and inspected persisted outcomes in a disposable PostgreSQL database. MongoDB and ChromaDB ran locally. Gemini credentials were absent during that initial verification, so the speech-text extraction scenarios used the field-by-field fallback. Later live Gemini verification is described below.

| Assignment case | Observed outcome |
|---|---|
| 1. Presses 7 | The call stayed open, repeated the menu and retained the wrong key in call responses. |
| 2. No answer | The worker scheduled one retry, delivered a new prompt when due and closed after the second unanswered attempt. |
| 3. Confirms, then will be absent | The visit moved to on hold. The customer received cancellation and rescheduling choices. |
| 4. Tentative “after lunch” | The agent requested a specific start time. A second unclear response opened a human case. |
| 5. Requests a full slot | The decision reported the conflict, preserved the existing booking and accepted an available alternative. |
| 6. Burning smell | The worker opened an urgent operator case and persisted the handoff reason. |
| 7. Unknown total repair cost | The agent gave no invented price and opened a human case. A separate known-price test returned the authored ₹299 inspection fee and source ID. |
| 8. Do not call again | The customer was suppressed. A new outbound session was rejected. A scheduled retry was invalidated. |

Additional checks cover simultaneous claims for the last slot, overlapping windows, command replay after commit, checkpoint recovery between nodes, duplicate cancellation, conflicting idempotency keys, MongoDB redelivery, event cursors, multilingual collection, provider timeout, operator resumption and the training schema. The dashboard was exercised in Chrome for confirmation, cancellation, waitlist promotion, emergency escalation and human resolution.

The production frontend build passed. After correcting SELinux volume labels and adding a Chroma readiness check, Compose completed initialization and served the dashboard and board API on port 8080. All 33 tests passed inside Compose against an isolated PostgreSQL database. The suite used the local FAQ index and simulated model responses for provider checks. Live provider responses and hosted LangSmith links were captured later, as described below.

The latest regressions reproduce repeated “early morning” preferences and the conversation “i want to confirm the tommorows visit” followed by “at the earliest.” Natural confirmation records consent, and a broad time preference offers an available start without ending the call or changing the reservation. An explicit start time completes the booking. The running API and worker were verified to contain these changes; both the dashboard HTML and board API returned HTTP 200 through nginx on 2026-12-29. The full suite passed in 20.25 seconds with cloud model calls and tracing disabled, and the frontend production build passed again.

## Model-driven conversation handling

The extended suite passed all 48 tests in 19.45 seconds against the final backend image, including confirmation with several details in one reply, persisted time preferences, corrections to earlier details, explicit retractions, Hindi cancellation negation, earliest selection, excluded times, corrected time windows, and rejection of malformed model constraints. A model result containing both an exact selection and a broad preference is rejected and handed to an operator without moving the reservation. Integration tests use deterministic model responses at the LangChain boundary while exercising the actual extraction validation, graph, API and PostgreSQL writes. Provider tests also exercise the Gemini, Groq and Ollama adapters with simulated responses.

A separate live Gemini check on 2026-12-29 exercised three turns through FastAPI, LangGraph and an isolated PostgreSQL database: a confirmation containing appliance details and an earliest-afternoon preference; a correction from school to temple; and acceptance of the single offered 14:00 start. The original reservation remained intact through the first two turns. The third turn confirmed 14:00 with the corrected landmark. Tracing was disabled for this initial check. An exploratory extraction request also encountered a provider error; live availability and language accuracy are not guaranteed by the deterministic suite.

Four additional live preference checks passed: “anything except morning,” “after 2 pm, not at 2 pm,” “before 5 pm but not 2 pm,” and “morning, actually afternoon please.” Checks compared the semantics of the allowed starts rather than requiring one particular representation of equivalent bounds and exclusions.

## Shared LangSmith evidence

Captured on 2026-12-29 in the GCP APAC project `shramii-simulation`, using live Gemini and a fresh isolated PostgreSQL database. Each public link was verified through an independent HTTP request without LangSmith authentication. Only fictional inputs and outcomes are shared. [Capture metadata](langsmith-traces.json) records the run IDs and verification results.

| Trace | Observed result |
|---|---|
| [Successful repair booking](https://apac.smith.langchain.com/public/22f4f41d-280d-410c-bed0-9eb9ff7db093/r) | Retrieved the published ₹299 inspection fee, extracted confirmation and several details, offered the earliest afternoon start, preserved a correction from school to temple, and confirmed 14:00 only after acceptance. The original reservation stayed intact before acceptance. |
| [Failed FAQ retrieval](https://apac.smith.langchain.com/public/93eb3f67-c7d7-4ca5-8f9d-5443d581a110/r) | The actual `require_answer` function raised `KnowledgeGap` for “How much will the repair cost?” This is an expected lack-of-evidence failure. The same input was separately submitted through the full workflow and persisted an open human escalation without inventing a quote. |

The reproducible capture command refuses production databases and existing visits. Its three configuration guards and the existing suite passed together: 51 tests. Trace capture temporarily includes synthetic inputs and outputs for review, while the ordinary Compose services retain their input/output hiding settings.
