"""Application settings, loaded from environment variables (or a local .env file).

The server refuses to start if a required value is missing or if an unsafe
combination is configured (for example, disabling Twilio signature checks in prod).
"""
import re
from functools import lru_cache

import phonenumbers
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.market.mock import STOCKS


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
    gemini_fallback_model: str = "gemini-3.5-flash-lite"  # answers when the first model fails or hangs; empty = off
    llm_warmup: bool = True  # one tiny model request when a call connects (faster first answer)

    # Week-1 outbound test: calls may only go to this number
    owner_phone: str
    owner_pin: str = ""   # 4-8 digits; a call from OWNER_PHONE becomes the owner's only after this PIN
    admin_token: str  # long random string; protects POST /admin/call
    # Keys the one-way codes that stand in for phone numbers (app/privacy.py). Its own secret, so that
    # changing ADMIN_TOKEN doesn't forget who asked not to be called. Falls back to ADMIN_TOKEN.
    privacy_key: str = ""
    data_retention_days: int = 30        # call records and guests' demo data

    db_path: str = "./data/app.db"
    allowed_country_codes: str = "1"  # comma separated, e.g. "1,82"

    # Call limits
    max_call_seconds: int = 300
    max_turns: int = 20
    inbound_per_caller_per_day: int = 10
    inbound_global_per_day: int = 150
    outbound_global_per_day: int = 20
    inbound_minutes_per_day: int = 300   # everyone's talk time together: the ceiling on a day's cost

    # Week 3: alert watcher
    watcher_enabled: bool = True
    watch_interval_s: int = 30
    quiet_tz: str = "America/New_York"   # the owner's local time for quiet hours
    quiet_start_hour: int = 22           # no alert calls from 22:00 ...
    quiet_end_hour: int = 8              # ... until 08:00 (the demo trigger can override)
    alert_max_attempts: int = 2          # unanswered calls before giving up for the day
    alert_retry_minutes: int = 10

    # Morning briefing call to the owner (weekdays, QUIET_TZ local time). Off unless enabled.
    briefing_enabled: bool = False
    briefing_hour: int = 9               # the call goes out from this hour, retries within two hours
    briefing_symbols: str = "NVDA,AAPL,MSFT"   # used after the owner's own alert stocks, three in total

    # Barge-in (ConversationRelay). Defaults: "uh-huh" doesn't cut the agent off, the agent's own
    # words echoed by a speakerphone are ignored, and Twilio reports what it played.
    ignore_backchannel: bool = True
    echo_prompt_filtering: bool = True
    report_tokens_played: bool = True
    # "Speak slower" (config message during the call): Twilio's own default English voice at 0.8 of its speed.
    # Format: voice-model-speed_stability_similarity, speed 0.7 to 1.2. Empty VOICE_SLOW switches it off.
    voice_normal: str = "UgBBYS2sOqTuMpoF3BR0"
    voice_slow: str = "UgBBYS2sOqTuMpoF3BR0-flash_v2-0.8_1.0_1.0"
    sounds: bool = True                  # a short sound when something was saved
    # Start the answer while the caller is still talking, and use it only if the final words are the same.
    # Faster first words for some extra model requests (at most two a turn).
    early_answer: bool = True
    # Tell the speech recognizer during the call what may be said next (app/voice/hints.py).
    dynamic_hints: bool = True
    # Whether the caller is finished is decided from what they said, not only from the silence, so a pause in
    # the middle of a sentence isn't taken for the end. The minimum silence is Twilio's own default.
    turn_detection: bool = True
    turn_min_silence_ms: int = 300
    # If the connection between Twilio and this server breaks, the phone call stays up and comes back
    # (app/voice/ws.py), and a backup takes over if the voice or the speech recognition is down.
    application_reconnect: bool = True
    speech_failover: bool = True
    interrupt_sensitivity: str = "high"   # high | medium | low (Twilio's default is high)

    # Faster first words: Twilio sends the caller's words while they are still talking, and the
    # server starts the market lookups early (CallSession.on_partial).
    partial_prompts: bool = True

    # Quiet callers: after this many silent seconds the agent asks "Are you still there?", and after
    # as many again it says goodbye. 0 switches it off.
    silence_seconds: int = 12
    # A caller who hangs up mid-conversation and calls back within this many minutes picks up the
    # same stocks. 0 switches it off.
    resume_minutes: int = 5

    # Calls from the browser (Twilio Voice SDK, /call). Off unless all three are set.
    twilio_api_key_sid: str = ""
    twilio_api_key_secret: str = ""
    twilio_twiml_app_sid: str = ""
    web_calls_per_visitor_per_day: int = 5
    web_calls_per_day: int = 40

    # Real alert calls for guests, to a phone they proved is theirs (Twilio Verify). Off unless set.
    twilio_verify_service_sid: str = ""
    guest_alert_days: int = 7            # then the number and its alerts are deleted
    guest_calls_per_day: int = 2         # to one guest
    guest_outbound_per_day: int = 10     # to all guests, apart from the owner's budget
    verify_codes_per_day: int = 30       # to all numbers; three a day to any one number
    guest_quiet_start_hour: int = 21     # in the guest's own time zone, from their number
    guest_quiet_end_hour: int = 8

    # Made-up company names everywhere a caller or viewer can hear or see one (app/fiction.py).
    fictional_companies: bool = False

    # Hackathon judges: a caller who says "judge demo" and types this code gets a one-minute tour
    # that ends with a real alert call to their own, verified phone. Off unless set. Six digits.
    judge_code: str = ""
    judge_calls_per_day: int = 40        # to all judges, apart from the guests' budget
    judge_codes_per_day: int = 60        # texts to all judges, apart from the guests' budget
    # When the public demo is used up, callers may still type the judge code (/voice/judge-gate).
    judge_gate_per_day: int = 300        # times that short keypad prompt is offered, to vouched-for numbers and to others
    judge_inbound_per_day: int = 60      # judges let in that way

    # Call summary email after owner calls (Twilio SendGrid). Off unless all three are set.
    sendgrid_api_key: str = ""
    summary_email_to: str = ""
    summary_email_from: str = ""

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
        if self.privacy_key and len(self.privacy_key) < 24:
            raise ValueError("PRIVACY_KEY must be at least 24 characters")
        if self.data_retention_days < 8:
            raise ValueError("DATA_RETENTION_DAYS must be at least 8 (alert history covers a week)")
        if not (0 <= self.quiet_start_hour <= 23 and 0 <= self.quiet_end_hour <= 23):
            raise ValueError("quiet hours must be 0-23")
        if self.watch_interval_s < 5:
            raise ValueError("WATCH_INTERVAL_S must be at least 5")
        if not 0 <= self.briefing_hour <= 23:
            raise ValueError("BRIEFING_HOUR must be 0-23")
        unknown = [sym for sym in self.briefing_symbol_list if sym not in STOCKS]
        if unknown or not self.briefing_symbol_list:
            raise ValueError(f"BRIEFING_SYMBOLS must be demo stocks ({', '.join(STOCKS)}); got {unknown}")
        if self.briefing_enabled:
            start, end, hour = self.quiet_start_hour, self.quiet_end_hour, self.briefing_hour
            quiet = (hour >= start or hour < end) if start > end else (start <= hour < end)
            if quiet:
                raise ValueError("BRIEFING_HOUR is inside the quiet hours; pick an hour outside them")
        if self.owner_pin and not (self.owner_pin.isdigit() and 4 <= len(self.owner_pin) <= 8):
            raise ValueError("OWNER_PIN must be 4 to 8 digits")
        if self.judge_code and not (self.judge_code.isdigit() and len(self.judge_code) == 6):
            raise ValueError("JUDGE_CODE must be 6 digits")
        if self.interrupt_sensitivity not in ("high", "medium", "low"):
            raise ValueError("INTERRUPT_SENSITIVITY must be high, medium or low")
        if self.voice_slow and not re.fullmatch(r"\w{20}(-(flash|turbo)_v2(_5)?)?-(0\.[7-9]\d?|1\.[01]\d?|1\.20?)(_(0\.\d\d?|1\.00?)){2}",
                                                 self.voice_slow, re.A):
            raise ValueError("VOICE_SLOW must look like voiceid-flash_v2-0.8_1.0_1.0 (the v3 and v4 models have no speed)")
        if not 100 <= self.turn_min_silence_ms <= 1700:       # Twilio: at most 300 ms under its 2-second limit
            raise ValueError("TURN_MIN_SILENCE_MS must be 100 to 1700")
        web = (self.twilio_api_key_sid, self.twilio_api_key_secret, self.twilio_twiml_app_sid)
        if any(web) and not all(web):
            raise ValueError("browser calls need TWILIO_API_KEY_SID, TWILIO_API_KEY_SECRET and TWILIO_TWIML_APP_SID")
        if not (0 <= self.guest_quiet_start_hour <= 23 and 0 <= self.guest_quiet_end_hour <= 23):
            raise ValueError("guest quiet hours must be 0-23")
        for addr in (self.summary_email_to, self.summary_email_from):
            if addr and ("@" not in addr or " " in addr or len(addr) > 254):
                raise ValueError("SUMMARY_EMAIL_TO and SUMMARY_EMAIL_FROM must be email addresses")
        if self.machine_detection not in ("Enable", "off"):
            raise ValueError("MACHINE_DETECTION must be 'Enable' or 'off'")
        return self

    @property
    def web_call_enabled(self) -> bool:
        return bool(self.twilio_api_key_sid and self.twilio_api_key_secret and self.twilio_twiml_app_sid)

    @property
    def ws_url(self) -> str:
        if self.public_base_url.startswith("https://"):
            return "wss://" + self.public_base_url[len("https://"):] + "/ws"
        return "ws://" + self.public_base_url[len("http://"):] + "/ws"

    @property
    def briefing_symbol_list(self) -> list[str]:
        return list(dict.fromkeys(sym.strip().upper() for sym in self.briefing_symbols.split(",") if sym.strip()))

    @property
    def allowed_countries(self) -> set[int]:
        return {int(c) for c in self.allowed_country_codes.split(",") if c.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
