from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.execute("""
    ALTER TABLE visits ADD COLUMN service_date date NOT NULL
      DEFAULT ((now() AT TIME ZONE 'Asia/Kolkata')::date + 1);
    UPDATE visits v SET service_date=(s.starts AT TIME ZONE 'Asia/Kolkata')::date
      FROM bookings b JOIN slots s ON s.id=b.slot_id WHERE v.id=b.visit_id;
    ALTER TABLE visits ADD CONSTRAINT visit_status CHECK
      (status IN ('unconfirmed','confirmed','on hold','offered','waiting','human review','cancelled'));
    ALTER TABLE commands ADD CONSTRAINT command_kind CHECK (kind IN ('reply','no_answer','retry'));
    ALTER TABLE waitlist ADD CONSTRAINT waitlist_status CHECK
      (status IN ('waiting','offered','accepted','withdrawn'));
    """)


def downgrade():
    op.execute("""
    ALTER TABLE visits DROP COLUMN service_date, DROP CONSTRAINT visit_status;
    ALTER TABLE commands DROP CONSTRAINT command_kind;
    ALTER TABLE waitlist DROP CONSTRAINT waitlist_status;
    """)
