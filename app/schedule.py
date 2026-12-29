from sqlalchemy import text

from app.db import event, rows

HOUR = "extract(hour from starts at time zone 'Asia/Kolkata')"
SERVICE_DAY = "(starts AT TIME ZONE 'Asia/Kolkata')::date=(SELECT service_date FROM visits WHERE id=:v)"


def available_hours(conn, visit):
    return [
        row["hour"]
        for row in rows(
            conn,
            f"""SELECT DISTINCT {HOUR}::int AS hour FROM slots s LEFT JOIN bookings b ON b.slot_id=s.id
            WHERE {SERVICE_DAY} AND (b.visit_id IS NULL OR b.visit_id=:v) ORDER BY hour""",
            v=visit,
        )
    ]


def offer(conn, slot):
    if slot is None:
        return
    candidates = rows(
        conn,
        f"""SELECT w.visit_id FROM waitlist w JOIN visits v ON v.id=w.visit_id
      JOIN customers c ON c.id=v.customer_id JOIN slots s ON s.id=:s
      WHERE w.status='waiting' AND v.service_date=(s.starts AT TIME ZONE 'Asia/Kolkata')::date AND NOT c.suppressed AND (preferred_hour IS NULL OR preferred_hour={HOUR})
      ORDER BY queued_at,w.visit_id LIMIT 1 FOR UPDATE OF w SKIP LOCKED""",
        s=slot,
    )
    if candidates:
        visit = candidates[0]["visit_id"]
        event(
            conn,
            None,
            "waitlist_offer",
            dict(
                visit=visit,
                slot=slot,
                reason="Earliest eligible waiting customer for the released time slot.",
            ),
        )
        conn.execute(text("INSERT INTO bookings VALUES (:v,:s)"), dict(v=visit, s=slot))
        conn.execute(text("UPDATE waitlist SET status='offered' WHERE visit_id=:v"), dict(v=visit))
        conn.execute(text("UPDATE visits SET status='offered' WHERE id=:v"), dict(v=visit))


def allocate(conn, visit, hour):
    current = conn.scalar(text("SELECT slot_id FROM bookings WHERE visit_id=:v"), dict(v=visit))
    # Acquire technician capacity in a stable order, including the slot being released.
    rows(
        conn,
        f"SELECT id FROM slots WHERE ({HOUR}=:h AND {SERVICE_DAY}) OR id=:s ORDER BY id FOR UPDATE",
        h=hour,
        s=current,
        v=visit,
    )
    eligible = rows(
        conn,
        f"""SELECT s.id FROM slots s LEFT JOIN bookings b ON b.slot_id=s.id
      WHERE {SERVICE_DAY} AND {HOUR}=:h AND (b.visit_id IS NULL OR b.visit_id=:v)
      ORDER BY (b.visit_id IS NOT NULL) DESC,s.id LIMIT 1""",
        h=hour,
        v=visit,
    )
    if not eligible:
        free = available_hours(conn, visit)
        return False, "That slot is full. Available start times: " + (
            ", ".join(f"{hour:02}:00" for hour in free) or "none; request operator assistance"
        ) + "."
    slot = eligible[0]["id"]
    conn.execute(
        text(
            "INSERT INTO bookings VALUES (:v,:s) ON CONFLICT (visit_id) DO UPDATE SET slot_id=excluded.slot_id"
        ),
        dict(v=visit, s=slot),
    )
    if current != slot:
        offer(conn, current)
    conn.execute(text("UPDATE visits SET status='confirmed' WHERE id=:v"), dict(v=visit))
    conn.execute(text("UPDATE waitlist SET status='accepted' WHERE visit_id=:v"), dict(v=visit))
    return True, f"Visit confirmed for {hour:02}:00 IST. Technician capacity is reserved."


def cancel(conn, visit):
    slot = conn.scalar(
        text(
            "SELECT s.id FROM slots s JOIN bookings b ON b.slot_id=s.id WHERE b.visit_id=:v FOR UPDATE OF s"
        ),
        dict(v=visit),
    )
    conn.execute(text("DELETE FROM bookings WHERE visit_id=:v"), dict(v=visit))
    conn.execute(text("UPDATE visits SET status='cancelled' WHERE id=:v"), dict(v=visit))
    conn.execute(text("UPDATE waitlist SET status='withdrawn' WHERE visit_id=:v"), dict(v=visit))
    offer(conn, slot)
