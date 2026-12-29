import asyncio
import json
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.concurrency import run_in_threadpool

from app.db import engine, event, rows, uid
from app.schemas import Accepted, Board, Resolved, SessionOpened
from app.transport import Telephony, TextSimulator

api = FastAPI(title="Shramii Dispatch", version="1.0")
transport: Telephony = TextSimulator()
PREFIX = "/api/v1"


@api.exception_handler(OperationalError)
def unavailable(request, exc):
    return JSONResponse(
        status_code=503,
        content={"detail": "Database unavailable. Retry with the same command ID."},
        headers={"Retry-After": "2"},
    )


@api.exception_handler(IntegrityError)
def conflict(request, exc):
    return JSONResponse(
        status_code=409, content={"detail": "Conflicting operation. Refresh the current visit."}
    )


class Turn(BaseModel):
    id: UUID
    kind: Literal["reply", "no_answer"] = "reply"
    body: str = Field(default="", max_length=2000)


class Resolution(BaseModel):
    note: str = Field(min_length=1, max_length=500)


@api.get(PREFIX + "/board", response_model=Board)
def board():
    with engine.begin() as c:
        return dict(
            visits=rows(
                c,
                """SELECT v.*,c.name,c.suppressed,b.slot_id,s.id AS session
          FROM visits v JOIN customers c ON v.customer_id=c.id LEFT JOIN bookings b ON b.visit_id=v.id
          LEFT JOIN sessions s ON s.visit_id=v.id AND NOT s.closed ORDER BY v.id""",
            ),
            slots=rows(
                c,
                "SELECT s.*,t.name FROM slots s JOIN technicians t ON t.id=s.technician_id ORDER BY t.id,starts",
            ),
            waitlist=rows(c, "SELECT * FROM waitlist ORDER BY queued_at,visit_id"),
            escalations=rows(
                c,
                "SELECT e.*,c.session_id AS session FROM escalations e LEFT JOIN commands c ON c.id=e.command_id ORDER BY e.urgent DESC,e.id",
            ),
        )


@api.post(PREFIX + "/visits/{visit}/session")
def open_session(visit: int) -> SessionOpened:
    with engine.begin() as c:
        found = rows(
            c,
            """SELECT c.suppressed,v.status FROM visits v JOIN customers c ON c.id=v.customer_id
                     WHERE v.id=:v FOR UPDATE OF v,c""",
            v=visit,
        )
        if not found:
            raise HTTPException(404, "Unknown visit")
        if found[0]["suppressed"] or found[0]["status"] in ("cancelled", "waiting", "human review"):
            raise HTTPException(409, "Visit is not available for an outbound call")
        session = c.scalar(text("SELECT id FROM sessions WHERE visit_id=:v AND NOT closed"), dict(v=visit))
        if not session:
            session = uid()
            c.execute(text("INSERT INTO sessions(id,visit_id) VALUES (:s,:v)"), dict(s=session, v=visit))
            transport.dial(c, session)
        return SessionOpened(session=session)


@api.post(PREFIX + "/sessions/{session}/turns", status_code=202)
def turn(session: UUID, data: Turn) -> Accepted:
    if data.kind == "reply" and not data.body.strip():
        raise HTTPException(422, "Enter a customer response")
    with engine.begin() as c:
        active = rows(c, "SELECT closed FROM sessions WHERE id=:s FOR UPDATE", s=session)
        if not active:
            raise HTTPException(404, "Unknown session")
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:i,1))"), dict(i=str(data.id)))
        prior = rows(c, "SELECT * FROM commands WHERE id=:i", i=data.id)
        if prior:
            p = prior[0]
            if (p["session_id"], p["body"], p["kind"]) != (session, data.body, data.kind):
                raise HTTPException(409, "Command ID already used with different input")
            return Accepted(command=data.id)
        if active[0]["closed"]:
            raise HTTPException(409, "Call has ended")
        if c.scalar(
            text("SELECT count(*) FROM commands WHERE session_id=:s AND NOT done AND kind<>'retry'"),
            dict(s=session),
        ):
            raise HTTPException(409, "Wait for the previous response")
        c.execute(
            text("INSERT INTO commands(id,session_id,kind,body) VALUES (:i,:s,:k,:b)"),
            dict(i=data.id, s=session, k=data.kind, b=data.body),
        )
        transport.receive(c, session, data.id, data.kind, data.body)
        return Accepted(command=data.id)


def timeline(session, cursor):
    with engine.begin() as c:
        return rows(
            c,
            "SELECT id,kind,payload,created FROM events WHERE session_id=:s AND id>:i ORDER BY id LIMIT 100",
            s=session,
            i=cursor,
        )


@api.get(PREFIX + "/sessions/{session}/events")
def events(session: UUID, last_event_id: int = Header(0)):
    async def stream():
        cursor = last_event_id
        while True:
            batch = await run_in_threadpool(timeline, session, cursor)
            for e in batch:
                cursor = e["id"]
                yield f"id: {cursor}\ndata: {json.dumps(jsonable_encoder(dict(e)))}\n\n"
            if not batch:
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.75)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@api.post(PREFIX + "/escalations/{case}/resolve")
def resolve(case: int, data: Resolution) -> Resolved:
    with engine.begin() as c:
        cases = rows(c, "SELECT * FROM escalations WHERE id=:i FOR UPDATE", i=case)
        if not cases:
            raise HTTPException(404, "Unknown escalation")
        row = cases[0]
        if row["status"] == "resolved" and row["resolution"] != data.note:
            raise HTTPException(409, "Case already resolved")
        if row["status"] != "resolved":
            c.execute(
                text("UPDATE escalations SET status='resolved',resolution=:n WHERE id=:i"),
                dict(n=data.note, i=case),
            )
            c.execute(text("UPDATE visits SET status='on hold' WHERE id=:v"), dict(v=row["visit_id"]))
            event(c, None, "resolution", dict(case=case, visit=row["visit_id"], note=data.note))
        return Resolved(status="resolved")
