"""WhatsApp business-scoped user ids (up to 131 characters) are kept in contact_ref."""
import sqlalchemy as sa
from alembic import op

revision = '0034'
down_revision = '0033'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('chat_conversations') as batch:
        batch.alter_column('contact_ref', existing_type=sa.String(64), type_=sa.String(140),
                           existing_nullable=True)


def downgrade():
    with op.batch_alter_table('chat_conversations') as batch:
        batch.alter_column('contact_ref', existing_type=sa.String(140), type_=sa.String(64),
                           existing_nullable=True)
