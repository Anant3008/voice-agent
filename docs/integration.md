# Booking platform integration

This page describes the future adapter. The delivered simulator has a local API and never dials a phone number.

```mermaid
flowchart LR
    Platform[Existing booking platform] -->|visit.created or visit.updated| Adapter[Authenticated booking adapter]
    Adapter -->|persist visit and external ID| PG[(PostgreSQL)]
    Operator[Dispatch operator] --> UI[React console]
    UI -->|session and turn commands| API[FastAPI]
    API --> PG
    Provider[Telephony provider] -->|signed answer / keypad / final transcript| Adapter
    Adapter -->|normalized session turn| API
    PG --> Worker[LangGraph worker]
    Worker -->|schedule, hold or handoff| PG
    PG -->|transactional outbox| Relay[Event delivery]
    Relay -->|visit.confirmed / rescheduled / cancelled / escalated| Platform
    Relay --> Audit[(MongoDB)]
    PG -->|replayable SSE| UI
```

| Boundary | Contract and failure behavior |
|---|---|
| Platform → adapter | Carry platform visit ID, event ID, version, service date, appliance, consent and current reservation. Map external IDs to local customers and visits. Persist a unique inbound event before acknowledgement. Reject invalid payloads, ignore a duplicate and reconcile version gaps before changing a booking. |
| Provider → adapter | Verify provider signatures, associate the call ID with a session, map no-answer and DTMF explicitly and send only final speech transcripts. Use the provider event ID to derive a stable turn UUID. Recheck suppression before dialing. |
| Worker → platform | Publish a versioned outcome with visit ID, slot, reason and event ID after the booking transaction commits. Sign callbacks. Retry timeouts and transient failures with bounded backoff. Route exhausted events to operator review. Consumers deduplicate by event ID. |
| Recovery | PostgreSQL owns capacity and operation outcomes. Reconcile missed callbacks using the booking platform’s visit API. MongoDB and trace service outages must not reverse a committed booking. |

**Ownership.** Designate a single writer for technician reservations during integration. If the existing platform owns capacity, implement its atomic reserve/move API behind the scheduling service before enabling external bookings. The local simulator owns all its slots.
