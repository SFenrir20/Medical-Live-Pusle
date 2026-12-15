"""Index only the event queue and events without a broadcast."""
import sqlalchemy as sa
from alembic import op

revision = '0037'
down_revision = '0036'
branch_labels = None
depends_on = None

INDEXES = (
    ('ix_raw_events_pending', ['occurred_at', 'event_id'],
     'processed_at IS NULL AND broadcast_id IS NOT NULL'),
    ('ix_raw_events_unlinked', ['event_id'], 'broadcast_id IS NULL'),
)


def upgrade():
    pg = op.get_bind().dialect.name == 'postgresql'
    with op.get_context().autocommit_block():
        for name, columns, predicate in INDEXES:
            op.create_index(name, 'raw_events', columns, if_not_exists=True,
                            postgresql_concurrently=pg, postgresql_where=sa.text(predicate),
                            sqlite_where=sa.text(predicate))


def downgrade():
    pg = op.get_bind().dialect.name == 'postgresql'
    with op.get_context().autocommit_block():
        for name, _, _ in reversed(INDEXES):
            op.drop_index(name, table_name='raw_events', if_exists=True, postgresql_concurrently=pg)
