"""Stable case positions and smaller source-specific indexes."""

from alembic import op

revision = "006"
down_revision = "005"


def upgrade():
    op.execute("DROP INDEX auth_host")
    op.execute(
        "CREATE INDEX auth_host ON events(kind,host,occurred_at_utc) WHERE kind='linux'"
    )
    op.execute("DROP INDEX windows_lookup")
    op.execute(
        "CREATE INDEX windows_lookup ON events(source,event_code,host,occurred_at_utc) WHERE event_code IS NOT NULL"
    )
    op.execute("""CREATE TABLE case_timeline(
        case_id INTEGER NOT NULL REFERENCES cases,
        position INTEGER NOT NULL,
        event_id INTEGER NOT NULL REFERENCES events,
        role TEXT NOT NULL, alert_ids TEXT NOT NULL, login_actor TEXT,
        PRIMARY KEY(case_id,position)) WITHOUT ROWID""")
    op.execute("""CREATE INDEX case_login ON case_timeline(case_id,login_actor)
        WHERE login_actor IS NOT NULL""")
    op.execute("""INSERT INTO case_timeline
        SELECT ca.case_id,row_number() OVER (
          PARTITION BY ca.case_id ORDER BY e.occurred_at_utc,e.source_event_id,e.id),
          e.id,CASE WHEN max(ae.role='触发') THEN '触发' ELSE '上下文' END,group_concat(ae.alert_id),
          CASE WHEN e.kind='audit' AND e.action='LOGIN' AND e.outcome='SUCCESS' AND e.actor_id<>''
               THEN e.actor_id END
        FROM case_alerts ca JOIN alert_events ae USING(alert_id)
        JOIN events e ON ae.event_id=e.id GROUP BY ca.case_id,e.id""")
