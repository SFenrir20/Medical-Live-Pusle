"""Conversations that are not WhatsApp: Messenger and Instagram direct messages are identified by the
person's id on the platform (`contact_ref`), not by a phone, so `phone` becomes optional. Additive:
existing WhatsApp conversations are untouched."""
import sqlalchemy as sa
from alembic import op

revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint('ck_chat_channels_kind', 'chat_channels', type_='check')
    op.create_check_constraint(
        'ck_chat_channels_kind', 'chat_channels',
        "kind IN ('simulator','whatsapp_mirror','whatsapp_cloud','messenger','instagram')")
    op.alter_column('chat_conversations', 'phone', existing_type=sa.String(20), nullable=True)
    op.add_column('chat_conversations', sa.Column('contact_ref', sa.String(64)))
    op.create_unique_constraint('uq_chat_conversation_ref', 'chat_conversations',
                                ['channel_id', 'contact_ref'])


def downgrade():
    op.drop_constraint('uq_chat_conversation_ref', 'chat_conversations', type_='unique')
    op.drop_column('chat_conversations', 'contact_ref')
    op.execute("DELETE FROM chat_messages WHERE conversation_id IN "
               "(SELECT id FROM chat_conversations WHERE phone IS NULL)")
    op.execute("DELETE FROM chat_conversations WHERE phone IS NULL")
    op.alter_column('chat_conversations', 'phone', existing_type=sa.String(20), nullable=False)
    op.drop_constraint('ck_chat_channels_kind', 'chat_channels', type_='check')
    op.create_check_constraint(
        'ck_chat_channels_kind', 'chat_channels',
        "kind IN ('simulator','whatsapp_mirror','whatsapp_cloud')")
