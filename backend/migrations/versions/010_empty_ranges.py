"""Compact undo journal for contiguous runs with no prior links."""

from alembic import op

revision = "010"
down_revision = "009"


def upgrade():
    op.execute("""CREATE TABLE previous_empty(
        first_id INTEGER PRIMARY KEY, last_id INTEGER NOT NULL CHECK(last_id>=first_id))""")
