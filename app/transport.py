from typing import Protocol

from sqlalchemy import text

from app.db import event

MENU = "Press 1 to confirm tomorrow’s visit, 2 to cancel, 3 to reschedule."


class Telephony(Protocol):
    def dial(self, conn, session: str) -> None: ...
    def receive(self, conn, session, command, kind, body) -> None: ...


class TextSimulator:
    def dial(self, conn, session: str) -> None:
        event(conn, session, "prompt", {"reply": MENU})

    def receive(self, conn, session, command, kind, body):
        conn.execute(
            text("INSERT INTO call_responses VALUES (:i,:s,:b,:k)"),
            dict(i=command, s=session, b=body, k=kind),
        )
        event(conn, session, "customer", dict(command=str(command), kind=kind, body=body))
