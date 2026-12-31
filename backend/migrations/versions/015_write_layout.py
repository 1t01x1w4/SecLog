"""Version-local alert storage, direct short-term index updates."""

from alembic import op

revision = "015"
down_revision = "014"


def upgrade():
    # Freeze the boundary once. Even an interrupted publication or a full
    # rescan will use the original identity for every pre-upgrade rule.
    op.execute("""CREATE TABLE alert_layout(
        slot INTEGER PRIMARY KEY CHECK(slot=1), legacy_through INTEGER NOT NULL)""")
    op.execute("""INSERT INTO alert_layout
        SELECT 1,coalesce(max(id),0) FROM rule_versions""")
    for source in ("alerts", "prior_alerts"):
        op.execute(f"""CREATE VIEW public_{source} AS
            SELECT id,source,rule,version,group_key,start_at,end_at,trigger_id,
                   triggered_at,severity,
                   CASE WHEN length(fingerprint)=82 AND substr(fingerprint,1,1)='v'
                             AND substr(fingerprint,18,1)=':'
                        THEN substr(fingerprint,19) ELSE fingerprint END AS fingerprint,
                   snapshot,current,status FROM {source}""")

    installed = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT 1 FROM sqlite_schema WHERE name='entry_han' AND type='table'"
        )
        .scalar()
    )
    if not installed:
        return
    # No backfill: Han runs in quoted JSON strings and in raw note content
    # are identical. Keep task values separate and decode JSON escapes.
    for name, event, row in (
        ("add", "AFTER INSERT", "new"),
        ("remove", "BEFORE DELETE", "old"),
        ("old", "BEFORE UPDATE OF id,case_id,content,task", "old"),
        ("new", "AFTER UPDATE OF id,case_id,content,task", "new"),
    ):
        op.execute(f"DROP TRIGGER entry_han_{name}")
        columns = "entry_han,rowid,terms" if row == "old" else "rowid,terms"
        command = "'delete'," if row == "old" else ""
        op.execute(f"""CREATE TRIGGER entry_han_{name} {event} ON case_entries
            WHEN {row}.case_id IS NOT NULL AND ({row}.task IS NOT NULL OR
                length({row}.content)<>length(CAST({row}.content AS BLOB)))
            BEGIN
                INSERT INTO entry_han({columns}) VALUES({command}{row}.id,
                    han_terms({row}.case_id, CASE WHEN {row}.task IS NULL
                    THEN {row}.content ELSE {row}.content || ' ' || coalesce(
                        (SELECT group_concat(json_quote(lower(value)), ' ')
                         FROM json_each({row}.task)), '') END));
            END""")
    op.execute("DROP VIEW entry_terms")
