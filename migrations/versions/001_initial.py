from alembic import op

revision = "001"
down_revision = None


def upgrade():
    op.execute("""
    CREATE EXTENSION IF NOT EXISTS btree_gist;
    CREATE TABLE customers(id serial PRIMARY KEY, name text NOT NULL, suppressed boolean NOT NULL DEFAULT false);
    CREATE TABLE technicians(id serial PRIMARY KEY, name text NOT NULL);
    CREATE TABLE slots(id serial PRIMARY KEY, technician_id int NOT NULL REFERENCES technicians,
      starts timestamptz NOT NULL, ends timestamptz NOT NULL, CHECK(ends>starts),
      EXCLUDE USING gist(technician_id WITH =, tstzrange(starts,ends,'[)') WITH &&));
    CREATE TABLE visits(id serial PRIMARY KEY, customer_id int NOT NULL REFERENCES customers,
      appliance text NOT NULL, status text NOT NULL DEFAULT 'unconfirmed', details jsonb NOT NULL DEFAULT '{}');
    CREATE TABLE bookings(visit_id int PRIMARY KEY REFERENCES visits,slot_id int UNIQUE NOT NULL REFERENCES slots);
    CREATE TABLE waitlist(visit_id int PRIMARY KEY REFERENCES visits, queued_at timestamptz NOT NULL DEFAULT now(),
      status text NOT NULL DEFAULT 'waiting', preferred_hour int);
    CREATE TABLE escalations(id serial PRIMARY KEY, visit_id int REFERENCES visits, reason text NOT NULL,
      urgent boolean NOT NULL, status text NOT NULL DEFAULT 'open', resolution text);
    CREATE TABLE sessions(id uuid PRIMARY KEY,visit_id int NOT NULL REFERENCES visits, closed boolean NOT NULL DEFAULT false);
    CREATE UNIQUE INDEX active_session ON sessions(visit_id) WHERE NOT closed;
    CREATE TABLE commands(id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES sessions, kind text NOT NULL,
      body text NOT NULL, created timestamptz NOT NULL DEFAULT clock_timestamp(), due timestamptz NOT NULL DEFAULT now(),
      done boolean NOT NULL DEFAULT false, result jsonb, attempts int NOT NULL DEFAULT 0);
    CREATE INDEX pending_work ON commands(due,created) WHERE NOT done;
    CREATE TABLE call_responses(command_id uuid PRIMARY KEY REFERENCES commands, session_id uuid REFERENCES sessions,
      body text NOT NULL,kind text NOT NULL);
    CREATE TABLE events(id bigserial PRIMARY KEY, session_id uuid REFERENCES sessions, kind text NOT NULL,
      payload jsonb NOT NULL, created timestamptz NOT NULL DEFAULT now(), delivered boolean NOT NULL DEFAULT false);
    CREATE INDEX timeline ON events(session_id,id);
    """)


def downgrade():
    op.execute(
        "DROP TABLE events,call_responses,commands,sessions,escalations,waitlist,bookings,visits,slots,technicians,customers"
    )
