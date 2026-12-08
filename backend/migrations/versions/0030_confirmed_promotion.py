"""Recover the individually confirmed Cloud promotion after the sender split."""
import sqlalchemy as sa
from alembic import op

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None


def recover(db, sender):
    # The previous schema had no business-number field. Match the user's evidence
    # (recipient suffix, content and local delivery time) before moving any history.
    rows = db.execute(sa.text("""
        SELECT m.id, m.created_at, m.author_id, m.broadcast_id, c.sender_key, c.phone
        FROM chat_messages m JOIN chat_conversations c ON c.id = m.conversation_id
        WHERE c.channel_id = 'whatsapp-principal' AND c.sender_key IN ('', :sender)
          AND c.phone LIKE '+51%7302' AND m.direction = 'out'
          AND m.status IN ('sent', 'delivered', 'read') AND m.external_id LIKE 'wamid.%'
          AND lower(m.body) LIKE '%nuevo plan%cuotas%' AND lower(m.body) LIKE '%horarios%'
          AND m.created_at >= '2026-12-08 02:11:00+00' AND m.created_at < '2026-12-08 02:15:00+00'
        LIMIT 2
    """), {'sender': sender}).mappings().all()
    if len(rows) != 1:
        return
    row = rows[0]
    if row['author_id'] == 'broadcast:test':
        # Legacy test sends identified only the campaign. Attribute the test only
        # when every recorded tester of that campaign is the same user.
        testers = db.execute(sa.text("""
            SELECT DISTINCT actor FROM automation_audit
            WHERE entity = 'broadcast' AND entity_id = :campaign AND action = 'test'
            LIMIT 2
        """), {'campaign': str(row['broadcast_id'])}).scalars().all()
        if len(testers) == 1:
            db.execute(sa.text('UPDATE chat_messages SET author_id = :actor WHERE id = :id'),
                       {'actor': testers[0], 'id': row['id']})
    if row['sender_key'] == sender:
        return
    target = db.execute(sa.text("""
        INSERT INTO chat_conversations (channel_id, sender_key, phone, tags, bot_active,
                                        created_at, last_message_at)
        VALUES ('whatsapp-principal', :sender, :phone, '[]', false, :at, :at)
        ON CONFLICT (channel_id, sender_key, phone) DO UPDATE SET last_message_at =
            CASE WHEN chat_conversations.last_message_at > excluded.last_message_at
                 THEN chat_conversations.last_message_at ELSE excluded.last_message_at END
        RETURNING id
    """), {'sender': sender, 'phone': row['phone'], 'at': row['created_at']}).scalar_one()
    db.execute(sa.text('UPDATE chat_messages SET conversation_id = :target WHERE id = :id'),
               {'target': target, 'id': row['id']})


def upgrade():
    from livepulse.shared.config import settings
    if settings.wa_cloud_phone_number_id == '1571308896056493':
        recover(op.get_bind(), settings.wa_cloud_phone_number_id)


def downgrade():
    # Data correction: retain the confirmed sender and attribution.
    pass
