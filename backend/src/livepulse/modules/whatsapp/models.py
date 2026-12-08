from sqlalchemy import JSON, Column, DateTime, Index, Integer, LargeBinary, String, Text, func
from sqlalchemy.orm import deferred

from ...shared.db import Base


class MirrorEvent(Base):
    """Inbox deduplication. Commit this with the message, then acknowledge the gateway."""
    __tablename__ = 'wa_events'
    id = Column(String(36), primary_key=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MirrorReceipt(Base):
    """Receipts may precede their message. Preserve them, including their clock source."""
    __tablename__ = 'wa_receipts'
    external_id = Column(String(128), primary_key=True)
    phone = Column(String(20), nullable=False)
    sent_at = Column(DateTime(timezone=True))
    delivered_at = Column(DateTime(timezone=True))
    read_at = Column(DateTime(timezone=True))
    delivered_clock = Column(String(16))
    read_clock = Column(String(16))


class WaTemplate(Base):
    """A WhatsApp message template, as Meta has it (created and approved in Meta's WhatsApp Manager)."""
    __tablename__ = 'wa_templates'
    id = Column(String(64), primary_key=True)             # Meta's template id
    name = Column(String(200), nullable=False)
    language = Column(String(16), nullable=False)
    category = Column(String(20), nullable=False)         # MARKETING | UTILITY | AUTHENTICATION
    status = Column(String(20), nullable=False)           # APPROVED | PENDING | REJECTED | PAUSED | ...
    body = Column(Text, nullable=False)
    variables = Column(Integer, nullable=False, server_default='0')
    slot_fields = Column(JSON)
    image_url = Column(Text)
    image_mime = Column(String(16))
    image_data = deferred(Column(LargeBinary))
    components = Column(JSON, nullable=False, default=list)
    synced_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    def preview(self):
        labels = [button['text'] for component in self.components or []
                  if component.get('type') == 'BUTTONS' for button in component.get('buttons', [])
                  if button.get('text')]
        return {'image_url': self.image_url, 'buttons': labels}

    @property
    def needs_image(self):
        return not self.image_url and any(
            c.get('type') == 'HEADER' and c.get('format') == 'IMAGE' for c in self.components or [])

    __table_args__ = (Index('ix_wa_templates_name', 'name', 'language'),)
