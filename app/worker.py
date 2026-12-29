import logging
import os
import time

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from sqlalchemy import text

from app.db import dsn, engine, event, one, rows
from app.graph import build, decision
from app.language import extraction_chain

log = logging.getLogger("shramii.worker")


def process(graph):
    with engine.begin() as lock:
        work = rows(
            lock,
            """SELECT q.* FROM (
                SELECT DISTINCT ON (c.session_id) c.*,s.visit_id,s.closed
                FROM commands c JOIN sessions s ON s.id=c.session_id
                WHERE NOT c.done AND c.due<=now() ORDER BY c.session_id,c.due,c.created,c.id
            ) q ORDER BY q.due,q.created LIMIT 64""",
        )
        for cmd in work:
            session, command = str(cmd["session_id"]), str(cmd["id"])
            if lock.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:s,0))"), dict(s=session)):
                break
        else:
            return False
        latest = one(lock, "SELECT done,result FROM commands WHERE id=:i", i=command)
        if latest["done"]:
            return True
        cfg = {
            "configurable": {"thread_id": command},
            "metadata": {"session_id": session},
            "run_name": "Shramii call turn",
        }
        previous = rows(
            lock,
            """SELECT result FROM commands WHERE session_id=:s AND done AND result IS NOT NULL
                         ORDER BY created DESC LIMIT 1""",
            s=session,
        )
        state = dict(field="", history=[], details={}, misses=0, unanswered=0)
        if previous:
            state.update(previous[0]["result"])
        else:
            state["details"] = one(lock, "SELECT details FROM visits WHERE id=:v", v=cmd["visit_id"])[
                "details"
            ]
        state.update(
            session=session, command=command, visit=cmd["visit_id"], kind=cmd["kind"], body=cmd["body"]
        )
        try:
            snapshot = graph.get_state(cfg)
            needs_resume = snapshot.next and not snapshot.interrupts
            if needs_resume or (latest["result"] is None and not cmd["closed"]):
                started = time.monotonic()
                for update in graph.stream(
                    None if snapshot.next else state, cfg, stream_mode="updates", durability="sync"
                ):
                    for node in update:
                        with engine.begin() as audit:
                            event(
                                audit,
                                session,
                                "node",
                                dict(
                                    node=node,
                                    command=command,
                                    elapsed_ms=round((time.monotonic() - started) * 1000),
                                ),
                            )
        except Exception:
            log.exception("Graph failed for command %s", command)
            if cmd["attempts"] < 2:
                lock.execute(
                    text(
                        "UPDATE commands SET attempts=attempts+1,due=now()+interval '2 seconds' WHERE id=:i"
                    ),
                    dict(i=command),
                )
                return True
            decision(
                dict(state, action="handoff", reply="Workflow recovery exhausted. Operator review required.")
            )
        lock.execute(text("UPDATE commands SET done=true WHERE id=:i"), dict(i=command))
        return True


def resume_operator(graph):
    with engine.begin() as c:
        cases = rows(
            c,
            """SELECT e.id,e.resolution,e.command_id,cmd.session_id FROM escalations e
            JOIN commands cmd ON cmd.id=e.command_id WHERE cmd.done AND e.status='resolved' AND NOT e.resumed
            ORDER BY e.id LIMIT 1 FOR UPDATE OF e SKIP LOCKED""",
        )
        if not cases:
            return
        case = cases[0]
        cfg = {"configurable": {"thread_id": str(case["command_id"])}}
        if graph.get_state(cfg).interrupts:
            graph.invoke(Command(resume=case["resolution"]), cfg, durability="sync")
        c.execute(text("UPDATE escalations SET resumed=true WHERE id=:i"), dict(i=case["id"]))
        event(c, case["session_id"], "human_resolution", dict(case=case["id"], note=case["resolution"]))


def deliver(collection):
    with engine.begin() as c:
        batch = rows(
            c, "SELECT * FROM events WHERE NOT delivered ORDER BY id LIMIT 100 FOR UPDATE SKIP LOCKED"
        )
        for e in batch:
            collection.replace_one(
                {"_id": e["id"]},
                dict(
                    _id=e["id"],
                    session=str(e["session_id"]),
                    kind=e["kind"],
                    payload=e["payload"],
                    created=e["created"],
                ),
                upsert=True,
            )
            c.execute(text("UPDATE events SET delivered=true WHERE id=:i"), dict(i=e["id"]))


def main():
    extraction_chain()
    mongo = MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=1500, socketTimeoutMS=3000)
    collection = mongo.shramii.execution
    retry_mongo_at = 0
    index_ready = False
    with PostgresSaver.from_conn_string(dsn) as saver:
        graph = build(saver)
        while True:
            worked = process(graph)
            resume_operator(graph)
            if time.monotonic() >= retry_mongo_at:
                try:
                    if not index_ready:
                        collection.create_index("payload.handoff")
                        index_ready = True
                    deliver(collection)
                except PyMongoError:
                    log.exception("Mongo delivery deferred")
                    retry_mongo_at = time.monotonic() + 15
            if not worked:
                time.sleep(0.35)


if __name__ == "__main__":
    main()
