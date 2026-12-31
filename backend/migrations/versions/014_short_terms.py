"""Case-scoped Han unigrams and bigrams, without positions or a text copy."""

from alembic import op

revision = "014"
down_revision = "013"


def upgrade():
    if (
        not op.get_bind()
        .exec_driver_sql(
            "SELECT 1 FROM sqlite_schema WHERE name='entry_fts' AND type='table'"
        )
        .scalar()
    ):
        # 013 uses literal scans on minimal SQLite builds.
        return

    op.execute("""CREATE VIRTUAL TABLE entry_han USING fts5(
        terms,content='',columnsize=0,detail=none,tokenize='ascii')""")
    # Plain ASCII notes cannot contain Han. Compare byte and character lengths
    # so embedded NULs still take the safe path. A task can contain JSON escapes.
    op.execute("""CREATE VIEW entry_terms AS
        SELECT c.id,han_terms(c.case_id,t.body) AS terms
        FROM case_entries c JOIN entry_text t ON t.id=c.id
        WHERE c.case_id IS NOT NULL AND
          (c.task IS NOT NULL OR length(c.content)<>length(CAST(c.content AS BLOB)))""")
    op.execute("""INSERT INTO entry_han(rowid,terms)
                  SELECT id,terms FROM entry_terms""")
    add = """INSERT INTO entry_han(rowid,terms)
             SELECT id,terms FROM entry_terms WHERE id=new.id;"""
    remove = """INSERT INTO entry_han(entry_han,rowid,terms)
                SELECT 'delete',id,terms FROM entry_terms WHERE id=old.id;"""
    for name, event, sql in (
        ("add", "AFTER INSERT", add),
        ("remove", "BEFORE DELETE", remove),
        ("old", "BEFORE UPDATE OF id,case_id,content,task", remove),
        ("new", "AFTER UPDATE OF id,case_id,content,task", add),
    ):
        op.execute(
            f"CREATE TRIGGER entry_han_{name} {event} ON case_entries BEGIN {sql} END"
        )
