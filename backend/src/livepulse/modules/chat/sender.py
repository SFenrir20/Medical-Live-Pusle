"""Identify a WhatsApp conversation by both the business line and the recipient."""
from ...shared.config import settings
from .models import ChatConversation

WHATSAPP = 'whatsapp-principal'


def active_sender() -> str:
    if settings.wa_send_via == 'cloud':
        return settings.wa_cloud_phone_number_id or 'cloud-unconfigured'
    return ''


def sender_for(channel_id: str) -> str:
    return active_sender() if channel_id == WHATSAPP else ''


def visible_sender():
    return ((ChatConversation.channel_id != WHATSAPP)
            | (ChatConversation.sender_key == active_sender()))
