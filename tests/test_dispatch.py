import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.postgres import PostgresSaver
from pymongo import MongoClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import graph as agents
from app.api import Resolution, Turn, api, timeline
from app.db import dsn, engine, one, rows
from app.graph import build
from app.init import seed
from app.language import Extraction, extraction_chain
from app.rag import answer
from app.schedule import allocate
from app.worker import deliver, process, resume_operator

client = TestClient(api)
FULL_HOUR = 9
FREE_HOUR = 14
EXAMPLES = 10
VISIT = 3


@pytest.fixture
def graph(monkeypatch):
    assert engine.url.database.endswith("_test"), "Use a dedicated database ending in _test"
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    extraction_chain.cache_clear()
    with engine.begin() as c:
        c.execute(text("TRUNCATE customers,technicians,events RESTART IDENTITY CASCADE"))
        seed(c)
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()
        yield build(saver)
    extraction_chain.cache_clear()


def session(visit=VISIT):
    reply = client.post(f"/api/v1/visits/{visit}/session")
    assert reply.status_code == 200, reply.text
    return reply.json()["session"]


def submit(s, body="", kind="reply"):
    data = Turn(id=uuid4(), body=body, kind=kind)
    response = client.post(f"/api/v1/sessions/{s}/turns", json=data.model_dump(mode="json"))
    assert response.status_code == 202, response.text
    return data


def respond(graph, s, body="", kind="reply"):
    submit(s, body, kind)
    assert process(graph)
    return [e["payload"] for e in timeline(s, 0) if e["kind"] == "decision"][-1]


def test_wrong_key_is_saved_and_reprompted(graph):
    s = session()
    result = respond(graph, s, "7")
    assert result["action"] == "wrong" and "Press 1" in result["reply"]
    with engine.begin() as c:
        assert one(c, "SELECT body FROM call_responses")["body"] == "7"


def test_no_answer_retries_once_and_closes_unconfirmed(graph):
    s = session()
    assert "A retry is due" in respond(graph, s, kind="no_answer")["reply"]
    with engine.begin() as c:
        c.execute(text("UPDATE commands SET due=now() WHERE kind='retry'"))
    assert process(graph)
    assert respond(graph, s, kind="no_answer")["closed"]


def test_absence_after_confirmation_holds_dispatch(graph):
    s = session()
    respond(graph, s, "1")
    assert respond(graph, s, "Actually, I will not be home")["action"] == "absent"
    with engine.begin() as c:
        assert one(c, "SELECT status FROM visits WHERE id=:v", v=VISIT)["status"] == "on hold"


def test_vague_time_requests_clarification(graph):
    s = session()
    assert respond(graph, s, "Come sometime after lunch, maybe")["action"] == "clarify"
    assert respond(graph, s, "maybe")["handoff"]


def test_repeated_early_morning_preference_offers_a_slot_without_booking(graph):
    morning_visit = 1
    s = session(morning_visit)
    for body in ("3", "its moving a lot", "its near the school"):
        respond(graph, s, body)
    for body in ("early morning would be good", "early morning"):
        outcome = respond(graph, s, body)
        assert "09:00 IST" in outcome["reply"]
        assert not outcome["closed"] and not outcome["handoff"]
        assert "hour" not in outcome["details"]
    assert respond(graph, s, "09:00")["closed"]


def test_spoken_confirmation_and_earliest_available_slot(graph):
    with engine.begin() as c:
        c.execute(
            text("""UPDATE visits SET details='{"problem":"Washer vibrates","landmark":"School"}'
                          WHERE id=:v"""),
            dict(v=VISIT),
        )
    s = session()
    confirmed = respond(graph, s, "i want to confirm the tommorows visit")
    assert confirmed["consent"] and confirmed["field"] == "hour"

    for reply in ("at the earliest", "as soon as possible"):
        proposed = respond(graph, s, reply)
        assert "14:00 IST" in proposed["reply"]
        assert "16:00" not in proposed["reply"]
        assert not proposed["closed"] and "hour" not in proposed["details"]
    with engine.begin() as c:
        assert one(c, "SELECT slot_id FROM bookings WHERE visit_id=:v", v=VISIT)["slot_id"] == VISIT
    assert respond(graph, s, "14:00")["closed"]


def test_full_slot_preserves_booking_then_accepts_alternative(graph):
    s = session()
    for body in ("3", "AC leaking", "मंदिर के पास"):
        respond(graph, s, body)
    assert "full" in respond(graph, s, str(FULL_HOUR))["reply"]
    with engine.begin() as c:
        assert one(c, "SELECT slot_id FROM bookings WHERE visit_id=:v", v=VISIT)["slot_id"] == VISIT
    assert respond(graph, s, str(FREE_HOUR))["closed"]


@pytest.mark.parametrize(
    ("body", "action"),
    [
        ("There is a burning smell", "urgent"),
        ("How much will the repair cost?", "handoff"),
        ("Do not call me again", "stop"),
    ],
)
def test_escalates_with_durable_reason(graph, body, action):
    s = session()
    result = respond(graph, s, body)
    assert result["action"] == action and result["handoff"]
    with engine.begin() as c:
        assert one(c, "SELECT reason FROM escalations")["reason"] == result["reply"]
    if action == "stop":
        assert client.post(f"/api/v1/visits/{VISIT}/session").status_code == 409


def test_duplicate_cancel_and_worker_replay_offer_only_one_slot(graph):
    s = session()
    request = submit(s, "2")
    process(graph)
    assert client.post(f"/api/v1/sessions/{s}/turns", json=request.model_dump(mode="json")).status_code == 202
    with engine.begin() as c:
        c.execute(text("UPDATE commands SET done=false WHERE id=:i"), dict(i=request.id))
    assert process(graph)
    with engine.begin() as c:
        assert len(rows(c, "SELECT visit_id FROM waitlist WHERE status='offered'")) == 1
        assert len(rows(c, "SELECT id FROM events WHERE kind='decision'")) == 1


def test_concurrent_allocations_serialize_the_last_slot(graph):
    def book(visit):
        with engine.begin() as c:
            return allocate(c, visit, FREE_HOUR)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(book, [1, 2])) == [False, True]


def test_overlapping_capacity_rejected(graph):
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO slots(technician_id,starts,ends) SELECT technician_id,starts,ends FROM slots LIMIT 1"
            )
        )


def test_mongo_handoff_delivery_can_be_replayed(graph):
    s = session()
    respond(graph, s, "burning smell")
    with MongoClient(os.environ["MONGO_URL"]) as mongo:
        collection = mongo.shramii_test[str(uuid4())]
        try:
            deliver(collection)
            with engine.begin() as c:
                c.execute(text("UPDATE events SET delivered=false"))
            deliver(collection)
            assert collection.count_documents({"payload.handoff": True}) == 1
        finally:
            collection.drop()


def test_training_examples_match_schema():
    examples = Path("data/training.jsonl").read_text().splitlines()
    assert len(examples) == EXAMPLES
    for line in examples:
        assert Extraction.model_validate(json.loads(line)["output"])


def test_grounded_reply_uses_local_price_list(graph):
    s = session()
    result = respond(graph, s, "What is the inspection fee?")
    assert result["action"] == "faq" and result["source"] == "inspection"
    assert "₹299" in result["reply"]
    assert answer("What is the warranty duration?") is None


def test_model_timeout_creates_single_handoff(graph):
    s = session()
    respond(graph, s, "1")
    with patch.object(agents, "extract", side_effect=TimeoutError("test model timeout")):
        result = respond(graph, s, "motor is leaking")
    assert result["handoff"] and "unavailable" in result["reply"]


def test_resume_after_calling_checkpoint(graph):
    s = session()
    cmd = submit(s, "2")
    cfg = {"configurable": {"thread_id": str(cmd.id)}}
    state = dict(
        session=s,
        command=str(cmd.id),
        visit=VISIT,
        kind=cmd.kind,
        body=cmd.body,
        field="",
        details={},
        history=[],
        misses=0,
        unanswered=0,
    )
    graph.invoke(state, cfg, interrupt_after=["calling"], durability="sync")
    assert graph.get_state(cfg).next == ("decision",)
    assert process(graph)
    assert [e["payload"]["action"] for e in timeline(s, 0) if e["kind"] == "decision"] == ["cancel"]


def test_sse_cursor_returns_only_later_events(graph):
    s = session()
    marker = timeline(s, 0)[-1]["id"]
    respond(graph, s, "7")
    batch = timeline(s, marker)
    assert batch and all(e["id"] > marker for e in batch)
    assert timeline(s, batch[-1]["id"]) == []


def test_opt_out_cancels_scheduled_retry(graph):
    s = session()
    respond(graph, s, kind="no_answer")
    respond(graph, s, "Do not call me again")
    with engine.begin() as c:
        assert not rows(c, "SELECT id FROM commands WHERE NOT done AND kind='retry'")


def test_hinglish_and_hindi_details_reach_confirmed_booking(graph):
    s = session()
    for value in ("1", "AC ka fan band hai", "मंदिर के पास"):
        respond(graph, s, value)
    result = respond(graph, s, "दोपहर दो बजे")
    assert result["details"] == dict(problem="AC ka fan band hai", landmark="मंदिर के पास", hour=FREE_HOUR)
    assert result["closed"]


def test_conflicting_idempotency_key_rejected(graph):
    s = session()
    cmd = submit(s, "1")
    changed = cmd.model_copy(update={"body": "2"})
    assert client.post(f"/api/v1/sessions/{s}/turns", json=changed.model_dump(mode="json")).status_code == 409


def test_operator_resolution_resumes_human_checkpoint(graph):
    s = session()
    result = respond(graph, s, "burning smell")
    cfg = {"configurable": {"thread_id": result["command"]}}
    assert graph.get_state(cfg).interrupts
    with engine.begin() as c:
        case = one(c, "SELECT id FROM escalations")["id"]
    note = Resolution(note="Reviewed with supervisor; dispatch remains on hold.")
    response = client.post(f"/api/v1/escalations/{case}/resolve", json=note.model_dump())
    assert response.status_code == 200
    resume_operator(graph)
    state = graph.get_state(cfg)
    assert not state.next and state.values["resolution"] == note.note


def test_model_confirmation_collects_details_and_persists_preference(graph):
    s = session()
    outputs = {
        "Yes, AC leaks, near the school; the earliest afternoon please": {
            "intent": "confirm",
            "problem": "AC leaks",
            "landmark": "School",
            "time_preference": {"start_hour": 12, "end_hour": 17, "earliest": True},
        },
        "Actually the landmark is the temple": {"landmark": "Temple"},
        "Yes, that time works": {"intent": "confirm", "hour": 14},
    }

    def model(inputs):
        if inputs["value"] == "Actually the landmark is the temple":
            assert inputs["details"]["landmark"] == "School"
            assert inputs["offered_hours"] == [14]
        return outputs[inputs["value"]]

    with patch("app.language.extraction_chain", return_value=RunnableLambda(model)):
        proposed = respond(graph, s, next(iter(outputs)))
        assert proposed["consent"] and proposed["field"] == "hour"
        assert proposed["details"] == {"problem": "AC leaks", "landmark": "School"}
        assert proposed["offered_hours"] == [14] and not proposed["closed"]
        corrected = respond(graph, s, "Actually the landmark is the temple")
        assert corrected["details"]["landmark"] == "Temple"
        assert corrected["offered_hours"] == [14] and not corrected["closed"]
        booked = respond(graph, s, "Yes, that time works")
    assert booked["closed"] and booked["details"] == {
        "problem": "AC leaks",
        "landmark": "Temple",
        "hour": 14,
    }


@pytest.mark.parametrize(
    ("utterance", "preference", "expected"),
    [
        ("Anything except morning", {"start_hour": 12}, [14, 16]),
        ("After two but not at two", {"start_hour": 15}, [16]),
        ("Before five, except two", {"end_hour": 17, "excluded_hours": [14]}, [16]),
        ("सबसे जल्दी आ जाइए", {"earliest": True}, [14]),
        ("morning, actually afternoon please", {"start_hour": 12, "end_hour": 17}, [14, 16]),
    ],
)
def test_model_time_constraints_offer_only_matching_capacity(graph, utterance, preference, expected):
    s = session()
    for body in ("1", "AC leaking", "School"):
        respond(graph, s, body)
    with patch(
        "app.language.extraction_chain",
        return_value=RunnableLambda(lambda inputs: {"time_preference": preference}),
    ):
        result = respond(graph, s, utterance)
    assert result["offered_hours"] == expected
    assert not result["closed"] and not result["handoff"]
    assert "hour" not in result["details"]
    with engine.begin() as c:
        assert one(c, "SELECT slot_id FROM bookings WHERE visit_id=:v", v=VISIT)["slot_id"] == VISIT


def test_model_can_retract_an_existing_detail_before_booking(graph):
    s = session()
    for body in ("1", "AC leaking", "School"):
        respond(graph, s, body)
    with patch(
        "app.language.extraction_chain",
        return_value=RunnableLambda(lambda inputs: {"clear_fields": ["landmark"], "hour": 14}),
    ):
        result = respond(graph, s, "2 pm works, but I gave the wrong landmark")
    assert result["field"] == "landmark" and "landmark" not in result["details"]
    assert result["details"]["hour"] == 14 and not result["closed"]


def test_unmatched_model_preference_does_not_offer_conflicting_times(graph):
    s = session()
    for body in ("1", "AC leaking", "School"):
        respond(graph, s, body)
    with patch(
        "app.language.extraction_chain",
        return_value=RunnableLambda(lambda inputs: {"time_preference": {"start_hour": 18}}),
    ):
        result = respond(graph, s, "Only after six in the evening")
    assert result["offered_hours"] == []
    assert "no" in result["reply"].lower() and not result["closed"]


@pytest.mark.parametrize("preference", [{"start_hour": 15}, {"earliest": True}])
def test_model_cannot_mix_an_exact_selection_with_a_broad_preference(graph, preference):
    s = session()
    for body in ("1", "AC leaking", "School"):
        respond(graph, s, body)
    with patch(
        "app.language.extraction_chain",
        return_value=RunnableLambda(lambda inputs: {"hour": 14, "time_preference": preference}),
    ):
        result = respond(graph, s, "Please find an afternoon time")
    assert result["handoff"]
    with engine.begin() as c:
        assert one(c, "SELECT slot_id FROM bookings WHERE visit_id=:v", v=VISIT)["slot_id"] == VISIT
