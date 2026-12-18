from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://livepulse:livepulse@localhost:5432/livepulse"
    lolcli_host: str = ""
    lolcli_database: str = ""
    lolcli_user: str = ""
    lolcli_password: str = ""
    lolcli_dni_type: str = ""
    # Worker: move branch-funnel cards from what LOLCLI says happened (read-only).
    lolcli_sync: bool = False
    # Worker: WhatsApp template sent before each appointment (name of an APPROVED template; empty = off).
    # Its variables: {{1}} branch, {{2}} hour range of the appointment.
    appointment_reminder_template: str = ""
    appointment_reminder_minutes: int = 120
    clerk_issuer: str = ""
    clerk_authorized_parties: list[str] = []
    # Roles are assigned in Clerk (user Public metadata: {"livepulse": {"role": "..."}}).
    # The session token carries them in this claim (Sessions > Customize session token:
    # {"metadata": "{{user.public_metadata}}"}).
    clerk_roles_claim: str = "metadata"
    # Optional. Only used when the session token does NOT carry the claim yet: the role is
    # then read from the Clerk Backend API. Never put this key in a frontend variable.
    clerk_secret_key: str = ""
    admin_user_ids: list[str] = []
    # Service tokens (Authorization: Bearer). Empty = that credential is disabled.
    social_live_token: str = ""          # Medical Social Live: write events
    medical360_token: str = ""           # Medical 360: read statistics
    medical360_export_token: str = ""    # Medical 360: also export detailed comments
    comments_retention_days: int = 30
    # A contact marked as contacted who sends the number AGAIN in the same live is only
    # suspicious after this many minutes (before that it is just the message in flight).
    alert_same_live_minutes: int = 10
    # Reminders for sales agents about chats still pending.
    reminder_first_minutes: int = 10
    reminder_second_minutes: int = 20
    # Automatic distribution of new contacts among the agents who are connected (round robin).
    # Off = the previous behavior (agents take unassigned contacts themselves).
    auto_assignment: bool = True
    # An agent is "connected" while her open app keeps sending heartbeats (every ~20 s).
    presence_offline_after_s: int = 60
    # A disconnected agent's pending contacts are redistributed after this extra wait, so a
    # reload or a short network cut does not move them.
    redistribute_grace_s: int = 60
    # Private messages are not captured by any integration. Flip only when one exists.
    dm_capture_connected: bool = False
    # TikTok Marketing API OAuth. Server-only; unrelated to the LIVE capture provider.
    tiktok_app_id: str = ""
    tiktok_app_secret: str = ""
    tiktok_messaging_app_secret: str = ""
    tiktok_messaging_business_id: str = ""
    tiktok_redirect_uri: str = ""
    tiktok_token_encryption_key: str = ""
    # Encrypts the keys saved from the admin screens (AI provider). Falls back to the TikTok key.
    app_encryption_key: str = ""
    # After a person writes in a conversation, the bot stays quiet there for this long.
    bot_pause_hours: int = 6
    # Private Docker service; never expose this token or URL to the browser.
    wa_gateway_url: str = ""
    # WhatsApp Cloud API (official, Meta). Empty = the webhook answers 503 and accepts nothing.
    wa_cloud_verify_token: str = ""
    wa_cloud_app_secret: str = ""
    wa_cloud_phone_number_id: str = ""
    wa_cloud_token: str = ""           # permanent token of the system user (sending, templates)
    wa_cloud_waba_id: str = ""         # WhatsApp Business account id (to read the templates)
    # Who sends WhatsApp messages: "mirror" (linked device, default) or "cloud" (official API). Flip to
    # "cloud" only after the real number was migrated to the Cloud API.
    wa_send_via: str = "mirror"
    # Messenger and Instagram direct messages (Meta Graph API). Empty = that platform is read-only.
    meta_graph_version: str = "v25.0"
    meta_messenger_page_id: str = ""
    meta_messenger_token: str = ""
    meta_instagram_account_id: str = ""      # empty = "me" (the account the token belongs to)
    meta_instagram_token: str = ""
    meta_instagram_api: str = "https://graph.facebook.com"   # graph.instagram.com for Instagram Login tokens
    wa_gateway_token: str = ""
    cors_origins: list[str] = []
    # Captura TikTok: account_id interno -> usuario TikTok (sin @).
    tiktok_accounts: dict[str, str] = {"medical": "medical.cirugias", "medical-2": "medical.cirugias2"}
    monitor_reconnect_base_s: float = 2.0
    monitor_reconnect_max_s: float = 60.0
    # Gracia antes de confirmar fin de LIVE tras LiveEndEvent (s).
    monitor_end_grace_s: float = 120.0

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
