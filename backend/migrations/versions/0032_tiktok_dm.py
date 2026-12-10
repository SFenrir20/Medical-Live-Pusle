"""Allow inbound TikTok DMs in CRM conversations."""
from alembic import op

revision = '0032'
down_revision = '0031'
branch_labels = None
depends_on = None


def set_kinds(kinds):
    op.drop_constraint('ck_chat_channels_kind', 'chat_channels', type_='check')
    op.create_check_constraint('ck_chat_channels_kind', 'chat_channels', 'kind IN (' + kinds + ')')


def upgrade():
    set_kinds("'simulator','whatsapp_mirror','whatsapp_cloud','messenger','instagram','tiktok'")


def downgrade():
    set_kinds("'simulator','whatsapp_mirror','whatsapp_cloud','messenger','instagram'")
