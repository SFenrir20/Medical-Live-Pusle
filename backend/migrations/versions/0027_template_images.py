"""Promotional images attached to WhatsApp templates."""
import sqlalchemy as sa
from alembic import op

revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('wa_templates', sa.Column('image_url', sa.Text()))
    op.add_column('wa_templates', sa.Column('image_mime', sa.String(16)))
    op.add_column('wa_templates', sa.Column('image_data', sa.LargeBinary()))


def downgrade():
    for column in ('image_data', 'image_mime', 'image_url'):
        op.drop_column('wa_templates', column)
