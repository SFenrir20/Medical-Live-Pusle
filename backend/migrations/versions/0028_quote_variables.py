"""Per-recipient quotation fields and named template slots."""
import sqlalchemy as sa
from alembic import op

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('wa_templates', sa.Column('slot_fields', sa.JSON()))
    op.add_column('automation_broadcast_recipients', sa.Column('quote_fields', sa.JSON()))


def downgrade():
    op.drop_column('automation_broadcast_recipients', 'quote_fields')
    op.drop_column('wa_templates', 'slot_fields')
