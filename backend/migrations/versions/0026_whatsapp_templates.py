"""WhatsApp Cloud API templates (read from Meta) and template-based broadcasts. Additive only."""
import sqlalchemy as sa
from alembic import op

revision = '0026'
down_revision = '0025'
branch_labels = None
depends_on = None

ts = sa.DateTime(timezone=True)


def upgrade():
    op.create_table(
        'wa_templates',
        sa.Column('id', sa.String(64), primary_key=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('language', sa.String(16), nullable=False),
        sa.Column('category', sa.String(20), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('variables', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('components', sa.JSON(), nullable=False),
        sa.Column('synced_at', ts, nullable=False, server_default=sa.text('now()')),
    )
    op.create_index('ix_wa_templates_name', 'wa_templates', ['name', 'language'])
    op.add_column('automation_broadcasts', sa.Column('template_name', sa.String(200)))
    op.add_column('automation_broadcasts', sa.Column('template_language', sa.String(16)))
    op.add_column('automation_broadcasts', sa.Column('template_variables', sa.JSON()))


def downgrade():
    for name in ('template_variables', 'template_language', 'template_name'):
        op.drop_column('automation_broadcasts', name)
    op.drop_index('ix_wa_templates_name', 'wa_templates')
    op.drop_table('wa_templates')
