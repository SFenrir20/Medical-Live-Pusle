"""Indexes so the funnels, contacts, home and the bell stop reading every chat message.

* who wrote to which chat (visibility with the official API) and which broadcast reached it;
* status receipts and failures looked up by Meta's message id;
* last_inbound_at filled for old chats, so "the person wrote" needs no look at the messages.
Built CONCURRENTLY: chats keep working while they are made."""
import sqlalchemy as sa
from alembic import op

revision = '0038'
down_revision = '0037'
branch_labels = None
depends_on = None

INDEXES = (
    ('ix_chat_messages_out_author', ['author_id', 'conversation_id'], "direction = 'out'"),
    ('ix_chat_messages_broadcast', ['broadcast_id', 'conversation_id'], 'broadcast_id IS NOT NULL'),
    ('ix_chat_messages_external_id', ['external_id'], 'external_id IS NOT NULL'),
)


def upgrade():
    pg = op.get_bind().dialect.name == 'postgresql'
    op.execute("""
        UPDATE chat_conversations SET last_inbound_at = (
            SELECT max(m.created_at) FROM chat_messages m
            WHERE m.conversation_id = chat_conversations.id AND m.direction = 'in')
        WHERE last_inbound_at IS NULL AND EXISTS (
            SELECT 1 FROM chat_messages m
            WHERE m.conversation_id = chat_conversations.id AND m.direction = 'in')""")
    with op.get_context().autocommit_block():
        for name, columns, predicate in INDEXES:
            op.create_index(name, 'chat_messages', columns, if_not_exists=True,
                            postgresql_concurrently=pg, postgresql_where=sa.text(predicate),
                            sqlite_where=sa.text(predicate))


def downgrade():
    pg = op.get_bind().dialect.name == 'postgresql'
    with op.get_context().autocommit_block():
        for name, _, _ in reversed(INDEXES):
            op.drop_index(name, table_name='chat_messages', if_exists=True, postgresql_concurrently=pg)
