"""Store the template displayed in the WhatsApp thread."""
import sqlalchemy as sa
from alembic import op

revision = '0031'
down_revision = '0030'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('chat_messages', sa.Column('reply_to_external_id', sa.String(128)))
    op.add_column('chat_messages', sa.Column('template_preview', sa.JSON()))
    # Legacy campaigns stored the body and campaign id only. Mark these previews as
    # reconstructed and use a template only when its name and locale identify one row.
    reconstruct_previews(op.get_bind())


def reconstruct_previews(db):
    messages = sa.table('chat_messages', sa.column('broadcast_id'), sa.column('external_id'),
                        sa.column('direction'), sa.column('template_preview', sa.JSON))
    broadcasts = sa.table('automation_broadcasts', sa.column('id'), sa.column('template_name'),
                          sa.column('template_language'))
    templates = sa.table('wa_templates', sa.column('name'), sa.column('language'),
                         sa.column('components', sa.JSON), sa.column('image_url'))
    rows = db.execute(sa.select(templates, sa.func.count().over(
        partition_by=[templates.c.name, templates.c.language]).label('matches'))).mappings()
    for row in rows:
        if row['matches'] != 1:
            continue
        buttons = [button['text'] for component in row['components'] or []
                   if component.get('type') == 'BUTTONS' for button in component.get('buttons', [])
                   if button.get('text')]
        if not (buttons or row['image_url']):
            continue
        campaigns = sa.select(broadcasts.c.id).where(broadcasts.c.template_name == row['name'],
                                                      broadcasts.c.template_language == row['language'])
        db.execute(messages.update().where(messages.c.broadcast_id.in_(campaigns),
                   messages.c.direction == 'out', messages.c.external_id.like('wamid.%'),
                   messages.c.template_preview.is_(None)).values(template_preview={
                       'image_url': row['image_url'], 'buttons': buttons, 'reconstructed': True}))


def downgrade():
    op.drop_column('chat_messages', 'template_preview')
    op.drop_column('chat_messages', 'reply_to_external_id')
