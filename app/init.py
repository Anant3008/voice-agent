from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import text

from app.db import dsn, engine
from app.rag import index_faq

ZONE = ZoneInfo("Asia/Kolkata")


def seed(conn):
    if conn.scalar(text("SELECT count(*) FROM visits")):
        return
    tomorrow = datetime.now(ZONE).date() + timedelta(days=1)
    slots = []
    for name in ["Kiran Rao", "Nisha Shah", "Dev Singh"]:
        tech = conn.scalar(text("INSERT INTO technicians(name) VALUES (:n) RETURNING id"), dict(n=name))
        for hour in [9, 11, 14, 16]:
            start = datetime.combine(tomorrow, time(hour), ZONE)
            slots.append(
                conn.scalar(
                    text("INSERT INTO slots(technician_id,starts,ends) VALUES (:t,:s,:e) RETURNING id"),
                    dict(t=tech, s=start, e=start + timedelta(hours=2)),
                )
            )
    names = [
        "Asha",
        "Kabir",
        "Meera",
        "Rohan",
        "Diya",
        "Arjun",
        "Sana",
        "Ishaan",
        "Tara",
        "Neel",
        "Leela",
        "Rehan",
        "Anika",
        "Vikram",
    ]
    for i, name in enumerate(names):
        customer = conn.scalar(text("INSERT INTO customers(name) VALUES (:n) RETURNING id"), dict(n=name))
        visit = conn.scalar(
            text("INSERT INTO visits(customer_id,appliance,status) VALUES (:c,:a,:s) RETURNING id"),
            dict(
                c=customer,
                a=["Washing machine", "Refrigerator", "Air conditioner"][i % 3],
                s="unconfirmed" if i < 10 else "waiting",
            ),
        )
        if i < 10:
            conn.execute(text("INSERT INTO bookings VALUES (:v,:s)"), dict(v=visit, s=slots[i]))
        else:
            conn.execute(text("INSERT INTO waitlist(visit_id) VALUES (:v)"), dict(v=visit))


if __name__ == "__main__":
    with engine.begin() as conn:
        seed(conn)
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()
    index_faq()
