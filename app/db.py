import os
from uuid import uuid4

from psycopg.types.json import Jsonb
from sqlalchemy import create_engine, text

URL = os.environ["DATABASE_URL"]
engine = create_engine(URL, pool_pre_ping=True)
dsn = URL.replace("postgresql+psycopg:", "postgresql:")


def rows(conn, sql, **params):
    return list(conn.execute(text(sql), params).mappings())


def one(conn, sql, **params):
    return conn.execute(text(sql), params).mappings().one()


def event(conn, session, kind, payload):
    conn.execute(
        text("INSERT INTO events(session_id,kind,payload) VALUES (:s,:k,:p)"),
        dict(s=session, k=kind, p=Jsonb(payload)),
    )


def uid():
    return str(uuid4())
