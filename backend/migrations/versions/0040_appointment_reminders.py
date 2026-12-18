"""Appointment reminders: one row per chat and appointment, so a reminder is never sent twice."""
import sqlalchemy as sa
from alembic import op

revision = '0040'
down_revision = '0039'
branch_labels = None
depends_on = None

BIG = sa.BigInteger().with_variant(sa.Integer, 'sqlite')


def upgrade():
    op.create_table(
        'crm_reminders',
        sa.Column('id', BIG, primary_key=True, autoincrement=True),
        sa.Column('conversation_id', BIG, sa.ForeignKey('chat_conversations.id'), nullable=False),
        sa.Column('appointment_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(12), nullable=False),
        sa.Column('message_id', BIG),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ux_crm_reminder', 'crm_reminders', ['conversation_id', 'appointment_at'], unique=True)


def downgrade():
    op.drop_index('ux_crm_reminder', table_name='crm_reminders')
    op.drop_table('crm_reminders')
