"""Keep WhatsApp histories separate when a recipient speaks to multiple business lines."""
import sqlalchemy as sa
from alembic import op

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None


def recover_confirmed_campaign(db, sender):
    # The old schema never recorded the business line. Only this production campaign
    # was individually identified during the cutover. A wamid alone cannot identify a sender.
    records = db.execute(sa.text("""
        SELECT m.id, c.phone, m.created_at
        FROM chat_messages m JOIN chat_conversations c ON c.id = m.conversation_id
        JOIN automation_broadcasts b ON b.id = m.broadcast_id
        WHERE c.channel_id = 'whatsapp-principal' AND c.sender_key = ''
          AND b.channel_id = c.channel_id AND lower(b.name) = 'reagendar'
          AND b.template_name = 'medical_reagendar_evaluacion' AND b.template_language = 'es_PE'
          AND b.total = 2 AND m.direction = 'out' AND m.external_id LIKE 'wamid.%'
          AND b.created_at >= '2026-12-08 00:00:00+00' AND b.created_at < '2026-12-08 01:00:00+00'
        ORDER BY m.created_at, m.id
    """)).mappings().all()
    for record in records:
        params = dict(record, sender=sender)
        target = db.execute(sa.text("""
            INSERT INTO chat_conversations (channel_id, sender_key, phone, tags, bot_active,
                                            created_at, last_message_at)
            VALUES ('whatsapp-principal', :sender, :phone, '[]', false, :created_at, :created_at)
            ON CONFLICT (channel_id, sender_key, phone)
            DO UPDATE SET last_message_at = excluded.last_message_at RETURNING id
        """), params).scalar_one()
        db.execute(sa.text("UPDATE chat_messages SET conversation_id = :target WHERE id = :id"),
                   dict(target=target, id=record['id']))


def upgrade():
    from livepulse.shared.config import settings
    op.add_column('chat_conversations', sa.Column('sender_key', sa.String(64),
                                                  nullable=False, server_default=''))
    op.drop_constraint('uq_chat_conversation_phone', 'chat_conversations', type_='unique')
    op.create_unique_constraint('uq_chat_conversation_phone', 'chat_conversations',
                                ['channel_id', 'sender_key', 'phone'])
    if settings.wa_cloud_phone_number_id == '1571308896056493':
        recover_confirmed_campaign(op.get_bind(), settings.wa_cloud_phone_number_id)


def downgrade():
    # The original constraint naturally rejects a downgrade if it would merge identities.
    op.drop_constraint('uq_chat_conversation_phone', 'chat_conversations', type_='unique')
    op.create_unique_constraint('uq_chat_conversation_phone', 'chat_conversations',
                                ['channel_id', 'phone'])
    op.drop_column('chat_conversations', 'sender_key')
