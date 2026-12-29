from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.execute("""
    ALTER TABLE escalations ADD COLUMN command_id uuid UNIQUE REFERENCES commands,
        ADD COLUMN resumed boolean NOT NULL DEFAULT false;
    """)


def downgrade():
    op.execute("ALTER TABLE escalations DROP COLUMN resumed, DROP COLUMN command_id")
