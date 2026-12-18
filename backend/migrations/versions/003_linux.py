"""Keep Linux authentication metadata separate from application identities."""

from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.execute("ALTER TABLE imports ADD COLUMN log_year INTEGER")
    op.execute("ALTER TABLE imports ADD COLUMN ignored INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE events ADD COLUMN kind TEXT NOT NULL DEFAULT 'audit'")
    op.execute("ALTER TABLE events ADD COLUMN host TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE events ADD COLUMN auth_method TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE events ADD COLUMN remote_port INTEGER")
    op.execute("ALTER TABLE events ADD COLUMN invalid_user INTEGER NOT NULL DEFAULT 0")
    op.execute("CREATE INDEX auth_host ON events(kind,host,occurred_at_utc)")
