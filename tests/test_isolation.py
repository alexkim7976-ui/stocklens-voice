"""Offline tests must never see the real .env: a real key there could change results, or send a
real email or text."""
import re
from pathlib import Path

from app.config import Settings, get_settings


def test_settings_do_not_come_from_the_env_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("SENDGRID_API_KEY=real\nTWILIO_VERIFY_SERVICE_SID=VAreal\n")
    monkeypatch.chdir(tmp_path)
    s = Settings()
    assert s.sendgrid_api_key == "" and s.twilio_verify_service_sid == ""
    get_settings.cache_clear()


def test_the_end_to_end_run_does_not_read_it_either():
    e2e = (Path(__file__).parent.parent / "scripts" / "e2e_fake_phone.py").read_text()
    assert re.search(r'Settings\.model_config\["env_file"\] = None', e2e)
