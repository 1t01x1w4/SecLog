"""Index closing checks and remember the time display mode across alert pages."""

from alembic import op

revision = "011"
down_revision = "010"


def upgrade():
    op.execute("CREATE INDEX entry_kind ON case_entries(case_id,kind,id)")
    op.execute(
        "CREATE INDEX cited_entry ON case_entries(case_id) WHERE event_id IS NOT NULL"
    )
    op.execute("ALTER TABLE cases ADD COLUMN force_utc INTEGER NOT NULL DEFAULT 0")
    op.execute("""CREATE VIEW case_clock AS
        SELECT ca.case_id, max(a.rule='R05') OR
          (max(a.rule='R04') AND max(a.rule!='R04')) AS utc
        FROM case_alerts ca JOIN alerts a ON a.id=ca.alert_id GROUP BY ca.case_id""")
    op.execute("""UPDATE cases SET force_utc=clock.utc FROM case_clock clock
                  WHERE cases.id=clock.case_id""")
