"""Materialize case-local history counts and a transactional substring index."""

from alembic import op
from sqlalchemy.exc import OperationalError

revision = "013"
down_revision = "012"


def upgrade():
    # Case detail is returned inside the write transaction on every new note.
    # Avoid re-counting the entire history while holding the writer turn.
    op.execute("""CREATE TABLE entry_totals(
        case_id INTEGER PRIMARY KEY REFERENCES cases ON DELETE CASCADE,
        total INTEGER NOT NULL CHECK(total >= 0))""")
    op.execute("""INSERT INTO entry_totals SELECT case_id,count(*) FROM case_entries
                WHERE case_id IS NOT NULL GROUP BY case_id""")
    inc = """INSERT INTO entry_totals(case_id,total) VALUES(new.case_id,1)
             ON CONFLICT(case_id) DO UPDATE SET total=total+1;"""
    dec = "UPDATE entry_totals SET total=total-1 WHERE case_id=old.case_id;"
    op.execute(f"""CREATE TRIGGER entry_count_add AFTER INSERT ON case_entries
                   WHEN new.case_id IS NOT NULL BEGIN {inc} END""")
    op.execute(f"""CREATE TRIGGER entry_count_remove AFTER DELETE ON case_entries
                   BEGIN {dec} END""")
    op.execute(f"""CREATE TRIGGER entry_count_move AFTER UPDATE OF case_id ON case_entries
                   WHEN old.case_id IS NOT new.case_id BEGIN
                   {dec}
                   INSERT INTO entry_totals(case_id,total)
                   SELECT new.case_id,1 WHERE new.case_id IS NOT NULL
                   ON CONFLICT(case_id) DO UPDATE SET total=total+1;
                   END""")
    try:
        op.execute("""CREATE VIRTUAL TABLE entry_fts USING fts5(
            scope,body,content='',columnsize=0,tokenize='trigram case_sensitive 1')""")
    except OperationalError as exc:
        if not any(
            message in str(exc.orig)
            for message in ("no such module: fts5", "no such tokenizer: trigram")
        ):
            raise
        # A minimal SQLite build can still use the original literal scan.
        return
    # Quote each value identically to the query, including embedded NULs.
    # This view also supplies the exact old tokens required by FTS5 deletion.
    op.execute("""CREATE VIEW entry_text AS
        SELECT id,'['||case_id||']' AS scope,
        json_quote(lower(content))||coalesce(
          (SELECT group_concat(json_quote(lower(value)),' ') FROM json_each(task)),'')
        AS body FROM case_entries""")
    op.execute("""INSERT INTO entry_fts(rowid,scope,body)
                  SELECT id,scope,body FROM entry_text""")
    add = """INSERT INTO entry_fts(rowid,scope,body)
             SELECT id,scope,body FROM entry_text WHERE id=new.id;"""
    remove = """INSERT INTO entry_fts(entry_fts,rowid,scope,body)
                SELECT 'delete',id,scope,body FROM entry_text WHERE id=old.id;"""
    for name, event, sql in (
        ("add", "AFTER INSERT", add),
        ("remove", "BEFORE DELETE", remove),
        ("old", "BEFORE UPDATE OF id,case_id,content,task", remove),
        ("new", "AFTER UPDATE OF id,case_id,content,task", add),
    ):
        op.execute(
            f"CREATE TRIGGER entry_text_{name} {event} ON case_entries BEGIN {sql} END"
        )
