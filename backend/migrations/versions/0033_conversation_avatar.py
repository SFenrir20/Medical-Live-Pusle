"""Photo of the person on Messenger / Instagram conversations."""
import sqlalchemy as sa
from alembic import op

revision = '0033'
down_revision = '0032'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('chat_conversations', sa.Column('avatar_url', sa.String(1024)))
    op.add_column('chat_conversations', sa.Column('avatar_at', sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column('chat_conversations', 'avatar_at')
    op.drop_column('chat_conversations', 'avatar_url')
