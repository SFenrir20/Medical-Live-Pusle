"""Files of Messenger / Instagram messages, copied from Meta's expiring links."""
import sqlalchemy as sa
from alembic import op

revision = '0035'
down_revision = '0034'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'chat_attachments',
        sa.Column('id', sa.BigInteger().with_variant(sa.Integer, 'sqlite'), primary_key=True, autoincrement=True),
        sa.Column('message_id', sa.BigInteger().with_variant(sa.Integer, 'sqlite'),
                  sa.ForeignKey('chat_messages.id'), nullable=False, unique=True),
        sa.Column('url', sa.Text()),
        sa.Column('mime', sa.String(100)),
        sa.Column('data', sa.LargeBinary()),
        sa.Column('size', sa.Integer()),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('fetched_at', sa.DateTime(timezone=True)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_table('chat_attachments')
