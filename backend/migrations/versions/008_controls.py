"""Explicit case membership and append-only audit records."""

from alembic import op

revision = "008"
down_revision = "007"


def upgrade():
    op.execute("""CREATE TABLE case_members(
        case_id INTEGER NOT NULL REFERENCES cases(id),
        username TEXT NOT NULL REFERENCES users(name),
        permission TEXT NOT NULL CHECK(permission IN ('read','edit')),
        PRIMARY KEY(case_id,username))""")
    op.execute("CREATE INDEX member_cases ON case_members(username,case_id)")
    op.execute("ALTER TABLE audit_log ADD COLUMN tag TEXT")
    # Existing rows are signed by database() in this same upgrade transaction.
    op.execute("""CREATE TRIGGER audit_immutable BEFORE UPDATE ON audit_log
        WHEN OLD.tag IS NOT NULL BEGIN SELECT RAISE(ABORT,'immutable audit'); END""")
    op.execute("""CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_log
        BEGIN SELECT RAISE(ABORT,'immutable audit'); END""")
    op.execute("""CREATE TRIGGER audit_append BEFORE INSERT ON audit_log
        WHEN NEW.tag IS NULL OR NEW.id != coalesce((SELECT max(id) FROM audit_log),0)+1
        BEGIN SELECT RAISE(ABORT,'invalid audit sequence'); END""")
