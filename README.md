# Shramii Dispatch

A local operations desk for tomorrow’s appliance repair visits. An operator opens a simulated call, collects English, Hindi or Hinglish replies and watches the agents update technician availability, waiting-list offers and human handoffs. The seed contains ten visits, three generalist technicians and four waiting customers. All customer data is fictional.

## Run

From the repository root with Docker Engine and Compose v2.24 or later:

```sh
docker compose up --build
```

Open [the dispatch desk](http://localhost:8080) or [the interactive API reference](http://localhost:8080/docs). The first build installs CPU PyTorch and downloads the multilingual embedding model. Allow several GB of free space in Docker’s image store, network access to the package registries and Hugging Face, and time for initialization. Named volumes retain the operational databases, vector index and model cache across restarts. Initialization seeds an empty database once. The service date remains the original seeded day when you restart.

Compose waits for Chroma’s heartbeat before indexing the FAQ. If startup pauses at `init`, run `docker compose logs -f chroma init` to see whether the model is still downloading. The volume mounts use shared SELinux labels so Chroma and the application can access their data on SELinux-enabled Docker hosts.

## Choose a language model provider

Copy `.env.example` to `.env`. Select one provider and set the matching values.

| `LLM_PROVIDER` | Required setup | Default model |
|---|---|---|
| `gemini` | Set `GEMINI_API_KEY`. Override with `GEMINI_MODEL`. | `gemini-2.5-flash` |
| `groq` | Set `GROQ_API_KEY`. Override with a tool-calling `GROQ_MODEL`. | `llama-3.3-70b-versatile` |
| `ollama` | Set `OLLAMA_API_KEY` for direct requests to Ollama Cloud. Override with `OLLAMA_MODEL`. | `gemma4:31b` |
| `offline` | No model server or API key. The agent collects one explicit field per turn. | Rules |

The sample `.env` selects Gemini. Without a provider setting, an existing Gemini key still enables Gemini and a keyless install uses offline mode. Ollama Cloud connects directly to `https://ollama.com` using your [Ollama API key](https://ollama.com/settings/keys). The extractor prompts for JSON and validates the response locally because cloud schema enforcement is unavailable. [Ollama Cloud quickstart](https://docs.ollama.com/quickstart) · [Structured outputs](https://docs.ollama.com/capabilities/structured-outputs)

After changing `.env`, run `docker compose up --build` to recreate the worker with the updated settings. Cloud providers require their own API key. Once configured, a provider error follows the human handoff path. FAQ retrieval still uses the local embedding model. For LangSmith, enable `LANGSMITH_TRACING` and set `LANGSMITH_API_KEY`.

The Compose port binds to loopback. This mock-data console assumes a trusted local operator and has no login.

**Try a call.** Open Asha’s appointment. Send `1`, then `Fridge se paani leak ho raha hai`, `मंदिर के पास` and `09:00`. Check the technician schedule. In a second call, cancel Kabir’s appointment with `2` and open the waiting list to see the next customer’s offer. A burning-smell report at any stage opens an urgent case. An operator can inspect the call, record a resolution and leave dispatch on hold.

## Execution and storage

```mermaid
flowchart TD
    UI[React dispatch desk] -->|commands| API[FastAPI / text telephony]
    API -->|commit inbound turn| PG[(PostgreSQL)]
    PG -->|due work| Call[Calling agent]
    Call -->|confirm, reschedule, free text| Detail[Detail agent]
    Call -->|keypad, opt-out, no answer| Decide[Decision agent]
    Detail -->|structured extraction| Model[LangChain / Ollama, Gemini or Groq]
    Detail -->|FAQ lookup| KB[ChromaDB / local embeddings]
    Detail --> Decide
    Decide -->|validated transaction| PG
    Decide -->|urgent, unknown or opted out| Human[Checkpointed human interrupt]
    Human -->|operator resolution| PG
    PG -->|ordered SSE events| UI
    PG -->|idempotent outbox delivery| Mongo[(MongoDB audit)]
    Call -. graph and model tracing .-> Smith[LangSmith]
```

| PostgreSQL tables | Responsibility |
|---|---|
| `customers`, `visits` | Contact suppression, service date, current repair details and dispatch state. |
| `technicians`, `slots`, `bookings` | Fixed two-hour IST windows, technician availability and current visit-to-slot reservations. The exclusion constraint rejects overlapping windows for the same technician. Unique booking keys protect each visit and slot. |
| `waitlist`, `escalations` | Queue order, preferred hour, offers, urgency, reason and operator resolution. A transaction assigns freed capacity to the earliest eligible waiting customer. |
| `sessions`, `commands`, `call_responses` | Call lifecycle, client idempotency key, pending/retried work, committed outcomes and original inputs. |
| `events`, LangGraph checkpoint tables | Replayable event stream, pending Mongo deliveries and recoverable agent execution. |

PostgreSQL owns operations that need a single transactional answer. The decision service locks the visit and capacity rows, rechecks eligibility and commits the booking, command result and decision event together. A failed move preserves the existing slot. The model receives no database tools.

A session carries conversation history, extracted fields, consent, clarification and retry counts. Each turn has a separate checkpoint thread keyed by command UUID. The worker restores the latest committed session context for a new turn, and resumes an interrupted turn from its own checkpoint. Replaying a committed decision returns its stored result. A no-answer schedules one simulated retry after a minute. Two unclear replies trigger human review. Configure these limits with `MAX_UNANSWERED`, `RETRY_SECONDS` and `MAX_UNCLEAR`. Suppression prevents new calls and overrides pending dial attempts.

With a configured model, ordinary free text goes through the selected LangChain extractor. It receives the collected details, conversation history, current time constraints and previously offered starts. A single reply can confirm a visit and provide several details. Corrections replace earlier values; an explicit retraction removes the old value and prompts for its replacement. Time preferences use a validated inclusive start hour, exclusive end hour, excluded hours and an earliest flag. For example, “anything except morning” restricts offers to afternoon or later, while “after 2 pm” excludes the 14:00 start. Preferences persist while other details are collected. The decision service filters real availability and asks for a specific start; accepting a single proposed start can select it through context. A preference alone never reserves capacity. Keypad commands, urgent reports and opt-outs retain immediate deterministic handling. Explicit offline mode uses the limited demo vocabulary rather than a model.

MongoDB stores variable-shape transcript, extraction and decision documents as one event per document. A unique event ID makes outbox redelivery safe. The Chroma collection indexes the authored FAQ and price list with local `paraphrase-multilingual-MiniLM-L12-v2` embeddings. Retrieval returns the published answer and source key when the cosine distance passes the threshold. Missing evidence and service failures go to an operator.

## API and audit

| Method and path | Behavior |
|---|---|
| `GET /api/v1/board` | Visits, technician slots, waitlist and escalation queue. |
| `POST /api/v1/visits/{visit}/session` | Open or reuse an active session, enforcing suppression and visit state. |
| `POST /api/v1/sessions/{session}/turns` | Submit `{"id":"<UUID>","kind":"reply","body":"1"}` or `kind: no_answer`. A 202 means the input is durably accepted. Reuse the UUID when retrying the same input. |
| `GET /api/v1/sessions/{session}/events` | SSE prompt, customer, node and decision events. Reconnect with `Last-Event-ID` to read subsequent events. |
| `POST /api/v1/escalations/{case}/resolve` | Submit `{"note":"Operator resolution"}`. The worker resumes the durable human interrupt. |

Validation errors return 422. Unknown resources return 404 on command endpoints. Stale operations and conflicting idempotency keys return 409. Database availability errors return 503. The UI displays server errors and reconnects the event stream after interruptions.

List tomorrow’s local schedule and find cases sent to a human:

```sh
docker compose exec -T postgres psql -U shramii -d shramii < docs/schedule.sql
docker compose exec mongo mongosh --quiet shramii --eval 'db.execution.find({"payload.handoff":true},{session:1,"payload.visit":1,"payload.reply":1})'
```

## Verification and submission

The suite requires the real Postgres, Mongo and seeded Chroma services. With Compose running, create a separate test database once, then migrate and test it. The fixture resets only a database whose name ends in `_test`. The test command disables paid model calls and remote test tracing.

```sh
docker compose exec postgres createdb -U shramii shramii_test
docker compose run --rm -e LLM_PROVIDER=offline -e LANGSMITH_TRACING=false \
  -e DATABASE_URL=postgresql+psycopg://shramii:local@postgres/shramii_test \
  api sh -ec 'alembic upgrade head && python -m pytest -q'
```

- [Three-minute captioned browser demonstration](docs/dispatch-demo.webm)
- [Observed test-case results and verification limits](docs/results.md)
- [One-page booking-platform integration design](docs/integration.md)
- [Schedule query](docs/schedule.sql) and [saved MongoDB handoff document](docs/handoff-document.json)
- [Ten structured Hindi, English and Hinglish JSONL training pairs](data/training.jsonl)
- [Assignment PDF](<Shramii - AI-ML Interns Assignment (1) (1).pdf>)

**LangSmith evidence.** Put `LANGSMITH_API_KEY` in the ignored local `.env` file. Set `LANGSMITH_ENDPOINT` for a regional deployment and `LANGSMITH_WORKSPACE_ID` when required by your key. GCP APAC uses `https://apac.api.smith.langchain.com`. A configured Gemini, Groq or Ollama model is required for the evidence capture.

- [Successful repair booking: live Gemini, FAQ, correction and confirmation](https://apac.smith.langchain.com/public/22f4f41d-280d-410c-bed0-9eb9ff7db093/r)
- [Failed FAQ retrieval: unsupported quote raises KnowledgeGap](https://apac.smith.langchain.com/public/93eb3f67-c7d7-4ca5-8f9d-5443d581a110/r)
- [Capture metadata and anonymous-access verification](docs/langsmith-traces.json)

Reproduce the evidence with a fresh test database:

```sh
docker compose exec -T postgres createdb -U shramii shramii_traces_test
docker compose run --rm --no-deps -v "$PWD:/app:z" \
  -e DATABASE_URL=postgresql+psycopg://shramii:local@postgres/shramii_traces_test \
  -e HF_HUB_OFFLINE=1 api sh -ec \
  'alembic upgrade head && python -m scripts.capture_langsmith_traces'
```

The capture refuses the operational database and existing visits. It records a successful call with a published inspection fee, several details in one reply, a landmark correction and acceptance of an offered start. The failed trace is the real *Retrieve published FAQ answer* exception for an unsupported total repair quote. The same question is also verified through the graph to create a human case. Both public links are read back without authentication before writing `docs/langsmith-traces.json`. Capture inputs and outputs contain fictional data and are visible in the shared evidence; normal Compose tracing keeps them hidden. The helper masks configured API keys before sending traces. Use LangSmith’s run view for latency and model token usage when reported by the provider.
