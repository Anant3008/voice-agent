import logging
import os
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from psycopg.types.json import Jsonb
from pydantic import PositiveInt, TypeAdapter
from sqlalchemy import text

from app.db import engine, event, one, uid
from app.language import Extraction, TimePreference, extract, local_extract
from app.rag import KnowledgeGap, require_answer
from app.schedule import allocate, available_hours, cancel
from app.transport import MENU

positive = TypeAdapter(PositiveInt)
MAX_UNANSWERED = positive.validate_python(os.environ.get("MAX_UNANSWERED", 2))
MAX_UNCLEAR = positive.validate_python(os.environ.get("MAX_UNCLEAR", 2))
RETRY_SECONDS = positive.validate_python(os.environ.get("RETRY_SECONDS", 60))
QUESTIONS = {
    "problem": "What problem are you seeing with the appliance?",
    "landmark": "What landmark should the technician look for?",
    "hour": "Which start time works for you? Please enter a time in IST.",
}


class State(TypedDict, total=False):
    session: str
    command: str
    visit: int
    kind: str
    body: str
    field: str
    details: dict
    history: list[str]
    misses: int
    unanswered: int
    consent: bool
    action: str
    reply: str
    time_preference: dict | None
    offered_hours: list[int]
    resolution: str
    reason: str
    source: str


def calling(s):
    value = s["body"].strip()
    action = local_extract(value, "").intent
    if s["kind"] in ("no_answer", "retry"):
        action = s["kind"]
    elif action in ("stop", "urgent"):
        pass
    elif value in ("1", "2", "3"):
        action = {"1": "confirm", "2": "cancel", "3": "reschedule"}[value]
    elif s["field"] or action == "question" or not value.isdigit():
        action = "extract"
    else:
        action = "wrong"
    return {"action": action, "reply": "", "source": ""}


def detail(s):
    fields = dict(s["details"])
    consent = s.get("consent", False)
    preference = s.get("time_preference")
    if s["action"] in ("confirm", "reschedule"):
        result = Extraction(intent=s["action"])
    else:
        try:
            result = extract(s["body"], s["field"], s["history"], s)
        except Exception:
            logging.getLogger(__name__).exception("Detail service failed for command %s", s["command"])
            return {
                "action": "handoff",
                "reply": "The language or knowledge service is unavailable. An operator will follow up.",
            }
    if result.intent in ("stop", "urgent", "absent", "cancel"):
        return {"action": result.intent}
    if result.intent in ("confirm", "reschedule"):
        consent = True
        if result.intent == "reschedule":
            fields.pop("hour", None)
            preference = None
    for name in result.clear_fields:
        fields.pop(name, None)
    if "hour" in result.clear_fields:
        preference = None
    if result.time_preference is not None:
        preference = result.time_preference.model_dump()
        fields.pop("hour", None)
    updates = result.model_dump(exclude_none=True, include={"problem", "landmark", "hour"})
    fields.update(updates)
    if result.hour is not None:
        preference = None
    context = {"details": fields, "consent": consent, "time_preference": preference}
    field = next((k for k in QUESTIONS if k not in fields), "")
    if result.intent == "question":
        try:
            source, reply = require_answer(s["body"])
        except KnowledgeGap:
            return {
                **context,
                "action": "handoff",
                "reply": "The published FAQ does not answer that question. A person will follow up.",
            }
        except Exception:
            logging.getLogger(__name__).exception("Knowledge service failed for command %s", s["command"])
            return {
                **context,
                "action": "handoff",
                "reply": "The language or knowledge service is unavailable. An operator will follow up.",
            }
        return {
            **context,
            "action": "faq",
            "field": field,
            "source": source,
            "reply": reply + " " + QUESTIONS.get(field, MENU),
        }
    if not (
        updates
        or result.clear_fields
        or result.time_preference is not None
        or result.intent in ("confirm", "reschedule")
    ):
        misses = s["misses"] + 1
        if misses >= MAX_UNCLEAR:
            return {"action": "handoff", "reply": "The request is still unclear after clarification."}
        return {
            "action": "clarify",
            "field": s["field"],
            "misses": misses,
            "reply": QUESTIONS.get(s["field"], MENU),
        }
    if not field and not consent:
        return {
            **context,
            "field": "",
            "action": "collect",
            "reply": "Press 1 to confirm these visit details or 3 to choose another time.",
        }
    return {
        **context,
        "field": field,
        "misses": 0,
        "action": "collect" if field else "allocate",
        "reply": QUESTIONS.get(field, ""),
    }


def decision(s):
    session, visit = s["session"], s["visit"]
    action, reply = s["action"], s["reply"]
    closed = False
    with engine.begin() as c:
        cmd = one(c, "SELECT result FROM commands WHERE id=:i FOR UPDATE", i=s["command"])
        if cmd["result"] is not None:
            return cmd["result"]
        customer = one(
            c,
            """SELECT c.id,c.suppressed FROM customers c JOIN visits v ON v.customer_id=c.id
                       WHERE v.id=:v FOR UPDATE OF v,c""",
            v=visit,
        )
        if customer["suppressed"] and action != "stop":
            action, reply, closed = "suppressed", "Contact is suppressed.", True
        elif action in ("stop", "urgent", "handoff"):
            if action == "stop":
                c.execute(text("UPDATE customers SET suppressed=true WHERE id=:i"), dict(i=customer["id"]))
                reply = "We will stop calling. Your appointment is held for operator review."
            if action == "urgent":
                reply = "An urgent appliance issue was reported. An operator will review it before dispatch."
            c.execute(
                text("INSERT INTO escalations(visit_id,reason,urgent,command_id) VALUES (:v,:r,:u,:i)"),
                dict(v=visit, r=reply, u=action == "urgent", i=s["command"]),
            )
            c.execute(text("UPDATE visits SET status='human review' WHERE id=:v"), dict(v=visit))
            closed = True
        elif action == "cancel":
            cancel(c, visit)
            reply, closed = "Visit cancelled. The slot has been released for the waiting list.", True
        elif action == "absent":
            c.execute(text("UPDATE visits SET status='on hold' WHERE id=:v"), dict(v=visit))
            s["field"] = ""
            s["consent"] = False
            s["details"].pop("hour", None)
            s["time_preference"] = None
            s["offered_hours"] = []
            reply = "Dispatch is on hold. Press 2 to cancel or 3 to reschedule."
        elif action in ("collect", "clarify") and s["field"] == "hour":
            preference = TimePreference.model_validate(s.get("time_preference") or {})
            hours = available_hours(c, visit)
            matching = [
                hour
                for hour in hours
                if preference.start_hour <= hour < preference.end_hour
                and hour not in preference.excluded_hours
            ]
            if preference.earliest:
                matching = matching[:1]
            s["offered_hours"] = matching
            times = ", ".join(f"{hour:02}:00 IST" for hour in matching)
            if not hours:
                reply = "No technician times are currently available. Your existing appointment is unchanged."
            elif not matching:
                reply = (
                    "No available start matches your preference. Please choose a different time preference."
                )
            elif preference.earliest:
                reply = (
                    f"The earliest available start is {times}. Reply with {matching[0]:02}:00 to choose it."
                )
            else:
                reply = f"Available starts matching your preference: {times}. Which exact time works for you?"
        elif action == "allocate":
            s["offered_hours"] = []
            closed, reply = allocate(c, visit, s["details"]["hour"])
            if not closed:
                s["field"] = "hour"
                s["details"].pop("hour")
        elif action == "wrong":
            reply = "That key is invalid. " + MENU
        elif action == "retry":
            reply = MENU
        elif action == "no_answer":
            c.execute(
                text("UPDATE commands SET done=true WHERE session_id=:s AND kind='retry'"), dict(s=session)
            )
            s["unanswered"] += 1
            closed = s["unanswered"] >= MAX_UNANSWERED
            reply = (
                f"No answer after {MAX_UNANSWERED} attempts. The reservation is retained."
                if closed
                else f"No answer. A retry is due in {RETRY_SECONDS} seconds."
            )
            if not closed:
                c.execute(
                    text("""INSERT INTO commands(id,session_id,kind,body,due)
                    VALUES (:i,:s,'retry','',now()+make_interval(secs => :delay))"""),
                    dict(i=uid(), s=session, delay=RETRY_SECONDS),
                )
        if action != "no_answer":
            c.execute(
                text("UPDATE commands SET done=true WHERE session_id=:s AND kind='retry' AND id<>:i"),
                dict(s=session, i=s["command"]),
            )
        c.execute(text("UPDATE visits SET details=:d WHERE id=:v"), dict(d=Jsonb(s["details"]), v=visit))
        if closed:
            c.execute(text("UPDATE sessions SET closed=true WHERE id=:s"), dict(s=session))
        history = (s["history"] + [s["body"], reply])[-20:]
        reason = {
            "collect": "Required visit details or explicit confirmation are still missing.",
            "clarify": "The customer gave a time preference. A specific start time is required."
            if s.get("time_preference")
            else "The customer’s input did not specify a usable value.",
            "faq": "The reply uses a published entry from the local FAQ.",
            "wrong": "The keypad choice was outside the confirmation menu.",
            "retry": "The previous simulated call was unanswered.",
        }.get(action, reply)
        result = dict(
            reason=reason,
            action=action,
            reply=reply,
            field=s["field"],
            details=s["details"],
            history=history,
            misses=s["misses"],
            consent=s.get("consent", False),
            unanswered=s["unanswered"],
            source=s.get("source", ""),
            time_preference=s.get("time_preference"),
            offered_hours=s.get("offered_hours", []) if s["field"] == "hour" else [],
        )
        event(
            c,
            session,
            "decision",
            dict(
                command=s["command"],
                visit=visit,
                **{k: v for k, v in result.items() if k != "history"},
                closed=closed,
                handoff=action in ("urgent", "handoff", "stop"),
            ),
        )
        c.execute(text("UPDATE commands SET result=:r WHERE id=:i"), dict(r=Jsonb(result), i=s["command"]))
    return result


def human_review(s):
    resolution = interrupt({"visit": s["visit"], "reason": s["reply"]})
    return {"resolution": resolution}


def build(saver):
    graph = StateGraph(State)
    for name, fn in [("calling", calling), ("detail", detail), ("decision", decision)]:
        graph.add_node(name, fn)
    graph.add_edge(START, "calling")
    graph.add_conditional_edges(
        "calling", lambda s: "detail" if s["action"] in ("extract", "confirm", "reschedule") else "decision"
    )
    graph.add_edge("detail", "decision")
    graph.add_node("human", human_review)
    graph.add_conditional_edges(
        "decision", lambda s: "human" if s["action"] in ("urgent", "handoff", "stop") else END
    )
    graph.add_edge("human", END)
    return graph.compile(checkpointer=saver)
