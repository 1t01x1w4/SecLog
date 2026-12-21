"""Local accounts, operation history, versioned detection and durable jobs."""

from alembic import op

revision = "007"
down_revision = "006"


def upgrade():
    op.execute("""CREATE TABLE users(
        name TEXT PRIMARY KEY, password TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('viewer','analyst','admin')),
        enabled INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL)""")
    op.execute("""CREATE TABLE sessions(
        digest TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(name),
        expires INTEGER NOT NULL)""")
    op.execute("""CREATE TABLE audit_log(
        id INTEGER PRIMARY KEY, recorded TEXT NOT NULL, actor TEXT NOT NULL,
        action TEXT NOT NULL, target TEXT NOT NULL, status INTEGER NOT NULL)""")
    op.execute("CREATE INDEX login_history ON audit_log(action,actor,recorded)")
    op.execute("CREATE INDEX actor_history ON audit_log(actor,id)")
    op.execute("""CREATE TABLE rule_versions(
        id INTEGER PRIMARY KEY, rule TEXT NOT NULL, version TEXT NOT NULL,
        enabled INTEGER NOT NULL, threshold INTEGER NOT NULL, minutes INTEGER NOT NULL,
        UNIQUE(rule,version))""")
    for rule, n, width in [
        ("R01", 5, 5),
        ("R02", 3, 10),
        ("R03", 1, 0),
        ("R04", 5, 5),
        ("R05", 5, 5),
    ]:
        op.execute(
            f"INSERT INTO rule_versions(rule,version,enabled,threshold,minutes) VALUES('{rule}','1.0',1,{n},{width})"
        )
    op.execute("""CREATE TABLE jobs(
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, full INTEGER NOT NULL,
        actor TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('queued','running','done','failed')), created TEXT NOT NULL,
        started TEXT, finished TEXT, result TEXT, error TEXT)""")
    op.execute(
        """CREATE UNIQUE INDEX active_job ON jobs(source) WHERE state IN ('queued','running')"""
    )
