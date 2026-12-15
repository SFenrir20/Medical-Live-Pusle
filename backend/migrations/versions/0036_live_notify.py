"""Real time: the database announces chat, funnel and assignment changes (PostgreSQL NOTIFY).

Only ids travel ({"k": kind, "c": conversation id}); each browser then reads what changed through the
normal endpoints, with its own permissions. SQLite (tests) has no NOTIFY: nothing to do there."""
from alembic import op

revision = '0036'
down_revision = '0035'
branch_labels = None
depends_on = None

TRIGGERS = (
    # (trigger, table, events, kind, conversation id column)
    ('chat_messages_live', 'chat_messages', 'INSERT OR UPDATE OF status', 'm', 'conversation_id'),
    ('chat_conversations_live', 'chat_conversations',
     'INSERT OR UPDATE OF stage, advisor_id, site_id, archived, result, tags, contact_name', 'c', 'id'),
    ('crm_pipeline_cards_live', 'crm_pipeline_cards', 'INSERT OR UPDATE OR DELETE', 'p', 'conversation_id'),
    ('phone_registry_live', 'phone_registry', 'UPDATE OF advisor_id, status', 'r', None),
)


def upgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    # Inside a savepoint: if anything here failed, the API must still start (the browsers would just
    # keep polling, and the listener does not claim to be live without these triggers).
    try:
        with op.get_bind().begin_nested():
            for _, _, _, kind, column in TRIGGERS:
                pick = (f"IF TG_OP = 'DELETE' THEN cid := OLD.{column}; ELSE cid := NEW.{column}; END IF;"
                        if column else '')
                op.execute(f"""
                    CREATE OR REPLACE FUNCTION live_notify_{kind}() RETURNS trigger AS $$
                    DECLARE cid bigint;
                    BEGIN
                        {pick}
                        PERFORM pg_notify('chat_live', json_build_object('k', '{kind}', 'c', cid)::text);
                        RETURN NULL;
                    END $$ LANGUAGE plpgsql""")
            for name, table, events, kind, _ in TRIGGERS:
                op.execute(f'DROP TRIGGER IF EXISTS {name} ON {table}')
                op.execute(f'CREATE TRIGGER {name} AFTER {events} ON {table} '
                           f'FOR EACH ROW EXECUTE FUNCTION live_notify_{kind}()')
    except Exception as exc:                                # noqa: BLE001
        print(f'WARNING live updates not installed ({type(exc).__name__}); the app keeps polling')


def downgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    for name, table, _, kind, _ in TRIGGERS:
        op.execute(f'DROP TRIGGER IF EXISTS {name} ON {table}')
        op.execute(f'DROP FUNCTION IF EXISTS live_notify_{kind}()')
