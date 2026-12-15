"""Channel-agnostic chat core: channels, conversations and messages.

Nothing here knows WhatsApp. A channel is an adapter (see channels.py): today the simulator and
the WhatsApp mirror, later the official API. Flows, the AI agent and broadcasts (module
`automation`) only talk to this core."""
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)

from ...shared.db import Base

PK_BIG = BigInteger().with_variant(Integer, 'sqlite')
CHANNEL_KINDS = ('simulator', 'whatsapp_mirror', 'whatsapp_cloud', 'messenger', 'instagram', 'tiktok')
# Channels shown in the inbox. WhatsApp ones identify the person by phone, the others by `contact_ref`.
DM_CHANNELS = ('messenger', 'instagram', 'tiktok')


class ChatChannel(Base):
    __tablename__ = 'chat_channels'
    id = Column(String(32), primary_key=True)
    kind = Column(String(24), nullable=False)
    name = Column(String(100), nullable=False)
    status = Column(String(16), nullable=False, server_default='active')   # active | disabled
    # Overrides of the safe defaults for this kind of channel (see policy.py).
    policy = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('simulator','whatsapp_mirror','whatsapp_cloud','messenger','instagram','tiktok')",
                        name='ck_chat_channels_kind'),
        CheckConstraint("status IN ('active','disabled')", name='ck_chat_channels_status'),
    )


class ChatConversation(Base):
    __tablename__ = 'chat_conversations'
    id = Column(PK_BIG, primary_key=True, autoincrement=True)
    channel_id = Column(String(32), ForeignKey('chat_channels.id'), nullable=False)
    sender_key = Column(String(64), nullable=False, server_default='')
    phone = Column(String(20))                               # E.164; empty for Messenger / Instagram
    contact_ref = Column(String(140))                        # the person's id on Messenger / Instagram / WhatsApp (BSUID)
    contact_name = Column(String(128))
    avatar_url = Column(String(1024))                        # Messenger / Instagram photo (Meta's CDN link, it expires)
    avatar_at = Column(DateTime(timezone=True))              # when the profile was last read from Meta
    registry_id = Column(PK_BIG)                             # phone_registry.id when it is known
    advisor_id = Column(String(64))
    tags = Column(JSON, nullable=False, default=list)
    # CRM: the stage lives on the contact when there is one; this is only for a WhatsApp-only number.
    stage = Column(String(10), nullable=False, server_default='new')
    result = Column(String(20))
    archived = Column(Boolean, nullable=False, server_default=text('false'))
    # The bot may answer only while this is true and now is past bot_paused_until. A person
    # writing in the conversation pauses it (human takeover).
    bot_active = Column(Boolean, nullable=False, server_default=text('true'))
    bot_paused_until = Column(DateTime(timezone=True))
    bot_replies = Column(Integer, nullable=False, server_default='0')   # AI answers in a row
    unread = Column(Integer, nullable=False, server_default='0')
    last_inbound_at = Column(DateTime(timezone=True))
    last_message_at = Column(DateTime(timezone=True))
    # Branch the patient was booked at (set automatically from the appointment message) and when.
    site_id = Column(PK_BIG)
    appointment_at = Column(DateTime(timezone=True))
    appointment_label = Column(String(80))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint('channel_id', 'sender_key', 'phone', name='uq_chat_conversation_phone'),
        UniqueConstraint('channel_id', 'contact_ref', name='uq_chat_conversation_ref'),
        Index('ix_chat_conversations_last', 'last_message_at'),
        Index('ix_chat_conversations_site', 'site_id'),
    )


class ChatMessage(Base):
    __tablename__ = 'chat_messages'
    id = Column(PK_BIG, primary_key=True, autoincrement=True)
    conversation_id = Column(PK_BIG, ForeignKey('chat_conversations.id'), nullable=False)
    direction = Column(String(3), nullable=False)             # in | out
    author_kind = Column(String(10), nullable=False)          # contact | agent | bot | system
    author_id = Column(String(255))
    body = Column(Text, nullable=False)
    status = Column(String(10), nullable=False)               # received | sent | failed | blocked
    error = Column(String(200))
    external_id = Column(String(128))                         # provider message id (idempotency)
    reply_to_external_id = Column(String(128))
    template_preview = Column(JSON(none_as_null=True))
    wa_request_id = Column(String(36), unique=True)
    media_id = Column(String(64))
    # What the attachment is (image, voice, audio, video, document, sticker), for the screen:
    # 'none' marks an old placeholder whose file could not be recovered.
    media_kind = Column(String(10))
    media_seconds = Column(Integer)
    media_name = Column(String(200))
    media_size = Column(Integer)
    sent_at = Column(DateTime(timezone=True))
    delivered_at = Column(DateTime(timezone=True))
    read_at = Column(DateTime(timezone=True))
    observed_at = Column(DateTime(timezone=True))
    historical = Column(Boolean, nullable=False, server_default=text('false'))
    flow_run_id = Column(PK_BIG)
    broadcast_id = Column(PK_BIG)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint('conversation_id', 'external_id', name='uq_chat_message_external'),
        CheckConstraint("direction IN ('in','out')", name='ck_chat_messages_direction'),
        CheckConstraint("author_kind IN ('contact','agent','bot','system')",
                        name='ck_chat_messages_author'),
        Index('ix_chat_messages_conv', 'conversation_id', 'created_at'),
        Index('ix_chat_messages_author', 'author_kind', 'created_at'),
        Index('ix_chat_messages_sent', 'conversation_id', 'sent_at'),
        # Who wrote to which chat (visibility with the official API) and status receipts (0038).
        Index('ix_chat_messages_out_author', 'author_id', 'conversation_id',
              postgresql_where=text("direction = 'out'"), sqlite_where=text("direction = 'out'")),
        Index('ix_chat_messages_broadcast', 'broadcast_id', 'conversation_id',
              postgresql_where=text('broadcast_id IS NOT NULL'), sqlite_where=text('broadcast_id IS NOT NULL')),
        Index('ix_chat_messages_external_id', 'external_id',
              postgresql_where=text('external_id IS NOT NULL'), sqlite_where=text('external_id IS NOT NULL')),
    )



class ChatAttachment(Base):
    """The file of a Messenger / Instagram message. Meta only gives a link that expires, so the file is
    copied here when it arrives (or, if that failed, the first time someone opens it)."""
    __tablename__ = 'chat_attachments'
    id = Column(PK_BIG, primary_key=True, autoincrement=True)
    message_id = Column(PK_BIG, ForeignKey('chat_messages.id'), nullable=False, unique=True)
    url = Column(Text)                                       # Meta's link; dropped once the file is here
    mime = Column(String(100))
    data = Column(LargeBinary)
    size = Column(Integer)
    attempts = Column(Integer, nullable=False, server_default='0')
    fetched_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class OptOut(Base):
    """People who asked not to receive automatic or mass messages. Never written to again by
    a bot or a broadcast (a person can still answer if they write first)."""
    __tablename__ = 'chat_opt_outs'
    phone = Column(String(20), primary_key=True)
    reason = Column(String(200))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
