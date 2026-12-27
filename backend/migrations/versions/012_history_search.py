"""Case-scoped history filters and direct lookup of a cited timeline event."""

from alembic import op

revision = "012"
down_revision = "011"


def upgrade():
    op.execute("CREATE INDEX entry_author ON case_entries(case_id,author,id)")
    op.execute("CREATE INDEX entry_time ON case_entries(case_id,recorded_at,id)")
    op.execute("""CREATE INDEX entry_event ON case_entries(case_id,event_id,id)
                WHERE event_id IS NOT NULL""")
    op.execute("DROP INDEX cited_entry")
    op.execute("CREATE UNIQUE INDEX timeline_event ON case_timeline(case_id,event_id)")
