"""Application settings, loaded from environment variables (or a local .env file).

The server refuses to start if a required value is missing or if an unsafe
combination is configured (for example, disabling Twilio signature checks in prod).
"""
from functools import lru_cache

import phonenumbers
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "dev"  # "dev" or "prod"
    public_base_url: str  # e.g. https://stocklens-voice.up.railway.app (no trailing slash)

    # Twilio
    twilio_account_sid: str
    twilio_auth_token: str
    twilio_number: str  # the Twilio number you bought, E.164 (+1...)
    machine_detection: str = "Enable"  # "Enable" or "off"

    # Gemini
    gemini_api_key: str
    gemini_model: str  # model id copied from Google AI Studio
    gemini_disable_thinking: bool = True  # lower latency on Flash models

    # Week-1 outbound test: calls may only go to this number
    owner_phone: str
    admin_token: str  # long random string; protects POST /admin/call

    db_path: str = "./data/app.db"
    allowed_country_codes: str = "1"  # comma separated, e.g. "1,82"

    # Call limits
    max_call_seconds: int = 300
    max_turns: int = 20
    inbound_per_caller_per_day: int = 10
    inbound_global_per_day: int = 150
    outbound_global_per_day: int = 20

    # Local simulator only. Never allowed in prod.
    skip_twilio_signature: bool = False

    @field_validator("public_base_url")
    @classmethod
    def _strip_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("owner_phone", "twilio_number")
    @classmethod
    def _e164(cls, v: str) -> str:
        num = phonenumbers.parse(v, None)
        if not phonenumbers.is_valid_number(num):
            raise ValueError(f"not a valid E.164 phone number: {v!r}")
        return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)

    @model_validator(mode="after")
    def _safety(self):
        if self.env not in ("dev", "prod"):
            raise ValueError("ENV must be 'dev' or 'prod'")
        if self.env == "prod":
            if self.skip_twilio_signature:
                raise ValueError("SKIP_TWILIO_SIGNATURE cannot be true in prod")
            if not self.public_base_url.startswith("https://"):
                raise ValueError("PUBLIC_BASE_URL must start with https:// in prod")
        if len(self.admin_token) < 24:
            raise ValueError("ADMIN_TOKEN must be at least 24 characters")
        if self.machine_detection not in ("Enable", "off"):
            raise ValueError("MACHINE_DETECTION must be 'Enable' or 'off'")
        return self

    @property
    def ws_url(self) -> str:
        if self.public_base_url.startswith("https://"):
            return "wss://" + self.public_base_url[len("https://"):] + "/ws"
        return "ws://" + self.public_base_url[len("http://"):] + "/ws"

    @property
    def allowed_countries(self) -> set[int]:
        return {int(c) for c in self.allowed_country_codes.split(",") if c.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
