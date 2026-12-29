"""Capture and publicly verify assignment evidence using only fresh, fictional test data."""

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy.engine import make_url

SUCCESS_TURNS = [
    "What is the inspection fee?",
    "Yes, confirm my visit: AC leaks, near the school. I need the earliest afternoon slot.",
    "Actually the landmark is the temple, not the school.",
    "Yes, that time works.",
]
UNKNOWN_QUOTE = "How much will the repair cost?"


def validate_configuration():
    if not os.getenv("LANGSMITH_API_KEY", "").strip():
        raise ValueError("LANGSMITH_API_KEY is required; set it in the local .env file")
    database = make_url(os.getenv("DATABASE_URL", "postgresql://localhost/"))
    if not database.database or not database.database.endswith("_test"):
        raise ValueError("Capture requires an isolated database ending in _test")
    provider = os.getenv("LLM_PROVIDER", "gemini" if os.getenv("GEMINI_API_KEY") else "offline")
    if provider.strip().lower() not in ("gemini", "groq", "ollama"):
        raise ValueError("Capture requires a configured cloud model, not offline mode")


def redact_credentials(value):
    if isinstance(value, dict):
        return {key: redact_credentials(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_credentials(item) for item in value]
    if isinstance(value, str):
        for name in (
            "LANGSMITH_API_KEY",
            "LANGCHAIN_API_KEY",
            "GEMINI_API_KEY",
            "GROQ_API_KEY",
            "OLLAMA_API_KEY",
        ):
            secret = os.getenv(name, "").strip()
            if secret:
                value = value.replace(secret, "<REDACTED>")
    return value


def capture(client, project):
    from fastapi.testclient import TestClient
    from langgraph.checkpoint.postgres import PostgresSaver
    from langsmith import trace, tracing_context
    from sqlalchemy import text

    from app.api import api, timeline
    from app.db import dsn, engine, one
    from app.graph import build
    from app.init import seed
    from app.language import extraction_chain
    from app.rag import KnowledgeGap, require_answer
    from app.worker import process

    extraction_chain()
    with engine.begin() as connection:
        if connection.scalar(text("SELECT count(*) FROM visits")):
            raise ValueError("Use a fresh migrated test database; capture never resets existing visits")
        seed(connection)
    api_client = TestClient(api)

    def open_call(visit):
        response = api_client.post(f"/api/v1/visits/{visit}/session")
        response.raise_for_status()
        return response.json()["session"]

    def turn(graph, session, body):
        response = api_client.post(
            f"/api/v1/sessions/{session}/turns", json={"id": str(uuid4()), "body": body}
        )
        response.raise_for_status()
        if not process(graph):
            raise RuntimeError("The submitted turn was not processed")
        return [row["payload"] for row in timeline(session, 0) if row["kind"] == "decision"][-1]

    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()
        graph = build(saver)
        with tracing_context(
            enabled=True,
            client=client,
            project_name=project,
            tags=["assignment-evidence", "synthetic-data"],
            metadata={"synthetic_data": True},
        ):
            with trace("Shramii successful repair booking", inputs={"turns": SUCCESS_TURNS}) as success:
                session = open_call(3)
                decisions = []
                for index, body in enumerate(SUCCESS_TURNS):
                    result = turn(graph, session, body)
                    decisions.append(result)
                    if result["handoff"]:
                        raise RuntimeError("The successful scenario unexpectedly opened a handoff")
                    if index == 0 and (result["action"] != "faq" or result["source"] != "inspection"):
                        raise RuntimeError("The published inspection fee was not retrieved")
                    if index in (1, 2):
                        if result["closed"] or result["offered_hours"] != [14]:
                            raise RuntimeError("A broad preference must offer 14:00 without booking")
                        with engine.begin() as connection:
                            if (
                                one(connection, "SELECT slot_id FROM bookings WHERE visit_id=3")["slot_id"]
                                != 3
                            ):
                                raise RuntimeError("The original reservation moved before acceptance")
                if not result["closed"] or result["details"].get("hour") != 14:
                    raise RuntimeError("The visit was not confirmed for 14:00")
                if "temple" not in result["details"]["landmark"].lower():
                    raise RuntimeError("The landmark correction was not preserved")
                success.end(outputs={"status": "confirmed", "decisions": decisions})

            failed_id = uuid4()
            try:
                require_answer(UNKNOWN_QUOTE, langsmith_extra={"run_id": failed_id})
            except KnowledgeGap:
                pass
            else:
                raise RuntimeError("The unsupported quote did not produce the expected KnowledgeGap")

        # Verify the failure's business outcome without creating a third shared trace.
        with tracing_context(enabled=False):
            session = open_call(1)
            handoff = turn(graph, session, UNKNOWN_QUOTE)
            if not handoff["handoff"] or handoff["action"] != "handoff":
                raise RuntimeError("The unsupported quote did not create a human handoff")
            with engine.begin() as connection:
                escalation = dict(
                    one(connection, "SELECT id,reason,status FROM escalations WHERE visit_id=1")
                )
    return success, failed_id, handoff, escalation


async def verify_and_share(client, project_id, run_id, expected_error):
    import httpx

    fields = ["ID", "NAME", "START_TIME", "END_TIME", "ERROR", "TRACE_ID", "RUN_TYPE"]
    for attempt in range(12):
        try:
            run = await client.runs.retrieve(str(run_id), project_id=project_id, selects=fields)
            if run.end_time:
                break
        except Exception:
            if attempt == 11:
                raise
        await asyncio.sleep(0.5)
    else:
        raise RuntimeError("The trace did not finish uploading")
    if bool(run.error) != expected_error:
        raise RuntimeError("The recorded trace does not have the expected success/error status")
    if expected_error and "KnowledgeGap" not in run.error:
        raise RuntimeError("The failure trace does not contain the real retrieval error")
    share = await client.runs.share.create(str(run_id), session_id=project_id, trace_id=str(run.trace_id))
    if not share.share_token:
        raise RuntimeError("LangSmith did not return a public share token")
    public_endpoint = f"{client.api_url.rstrip('/')}/api/v2/public/{share.share_token}/run/{run_id}"
    start_time = run.start_time.isoformat() if isinstance(run.start_time, datetime) else str(run.start_time)
    # An independent HTTP client supplies no LangSmith authentication headers.
    async with httpx.AsyncClient(timeout=20) as anonymous:
        response = await anonymous.get(
            public_endpoint,
            params=[("start_time", start_time), *(("selects", field) for field in fields)],
        )
        response.raise_for_status()
        public = response.json()
    if str(public.get("id")) != str(run_id) or bool(public.get("error")) != expected_error:
        raise RuntimeError("The public trace did not expose the expected recorded outcome")
    shared = await client.runs.retrieve(
        str(run_id), project_id=project_id, start_time=run.start_time, selects=["SHARE_URL"]
    )
    if not shared.share_url:
        raise RuntimeError("LangSmith did not return a public application URL")
    return {
        "run_id": str(run_id),
        "url": shared.share_url,
        "name": run.name,
        "outcome": "error" if expected_error else "success",
        "anonymous_read_verified": True,
    }


async def publish_traces(client, project_id, success_id, failed_id):
    return {
        "success": await verify_and_share(client, project_id, success_id, False),
        "failure": await verify_and_share(client, project_id, failed_id, True),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/langsmith-traces.json"))
    args = parser.parse_args()
    try:
        validate_configuration()
    except ValueError as error:
        parser.error(str(error))

    from langsmith import Client

    project = os.getenv("LANGSMITH_PROJECT", "shramii-simulation")
    client = Client(hide_inputs=False, hide_outputs=False, anonymizer=redact_credentials)
    try:
        success, failed_id, handoff, escalation = capture(client, project)
        client.flush(timeout=30)
        project_id = str(client.read_project(project_name=project).id)
        links = asyncio.run(publish_traces(client, project_id, success.id, failed_id))
        manifest = {
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "project": project,
            "synthetic_data": True,
            **links,
            "handoff_verification": {"action": handoff["action"], "escalation": escalation},
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(args.output)
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    except Exception as error:
        print(
            f"Capture incomplete ({type(error).__name__}); no verified manifest was written.", file=sys.stderr
        )
        return 1
    finally:
        client.flush(timeout=15)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
