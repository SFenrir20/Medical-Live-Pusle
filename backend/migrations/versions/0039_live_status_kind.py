"""Real time: a status change (sent / delivered / read) is announced as "s", a new message as "m".

Every outgoing message gets up to three receipts; announcing them as new messages made every open
board and list reload over and over. Only the open chat needs them."""
from alembic import op

revision = '0039'
down_revision = '0038'
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    try:
        with op.get_bind().begin_nested():
            op.execute("""
                CREATE OR REPLACE FUNCTION live_notify_m() RETURNS trigger AS $$
                BEGIN
                    PERFORM pg_notify('chat_live', json_build_object(
                        'k', CASE WHEN TG_OP = 'INSERT' THEN 'm' ELSE 's' END,
                        'c', NEW.conversation_id)::text);
                    RETURN NULL;
                END $$ LANGUAGE plpgsql""")
    except Exception as exc:                                # noqa: BLE001
        print(f'WARNING live status kind not installed ({type(exc).__name__})')


def downgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    op.execute("""
        CREATE OR REPLACE FUNCTION live_notify_m() RETURNS trigger AS $$
        BEGIN
            PERFORM pg_notify('chat_live', json_build_object('k', 'm', 'c', NEW.conversation_id)::text);
            RETURN NULL;
        END $$ LANGUAGE plpgsql""")
