"""Make the safety-event log append-only in the database.

Design section 9 gives the safety-event model a single owner and two
writers. The append API is the supported write path, but an audit log whose
only guarantee is that callers behave is not an audit log: a stray UPDATE
from a later task, or a hand-run statement in psql, would rewrite history
silently. These triggers make that impossible rather than discouraged.

Two are needed, not one. A ``FOR EACH ROW`` trigger never fires on a
whole-table wipe, so row-level protection alone leaves the log emptiable by a
single statement - the one operation an audit log can least afford.

Revision ID: 0002_safety_event_append_only
Revises: 0001_core_schema
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_safety_event_append_only"
down_revision: str | None = "0001_core_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION_NAME = "chaos_safety_event_append_only"
TRIGGER_NAME = "safety_event_append_only"
WIPE_TRIGGER_NAME = "safety_event_no_wholesale_wipe"

CREATE_FUNCTION = f"""
CREATE FUNCTION {FUNCTION_NAME}() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION
        'safety_event is append-only: % is not permitted', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;
"""

CREATE_TRIGGER = f"""
CREATE TRIGGER {TRIGGER_NAME}
BEFORE UPDATE OR DELETE ON safety_event
FOR EACH ROW EXECUTE FUNCTION {FUNCTION_NAME}();
"""


CREATE_WIPE_TRIGGER = f"""
CREATE TRIGGER {WIPE_TRIGGER_NAME}
BEFORE TRUNCATE ON safety_event
FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION_NAME}();
"""


def upgrade() -> None:
    op.execute(CREATE_FUNCTION)
    op.execute(CREATE_TRIGGER)
    op.execute(CREATE_WIPE_TRIGGER)


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {WIPE_TRIGGER_NAME} ON safety_event;")
    op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER_NAME} ON safety_event;")
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION_NAME}();")
