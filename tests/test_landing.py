"""L5: the first page of the site. Written first."""
from app.config import get_settings


def test_it_says_what_this_is_and_how_to_try_it(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    n = get_settings().twilio_number
    assert f'href="tel:{n}"' in r.text
    for must in ("StockLens Voice", 'href="/privacy"', 'href="/status"', "simulated", "not investment advice",
                 "github.com/alexkim7976-ui/stocklens-voice", "ConversationRelay", "<svg", 'lang="en"'):
        assert must in r.text, must


def test_it_is_locked_down_and_leaks_nothing(client):
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "unsafe-inline" not in csp and "<script" not in r.text
    assert r.headers["referrer-policy"] == "no-referrer"
    s = get_settings()
    for secret in (s.owner_phone, s.admin_token, s.twilio_auth_token, s.twilio_account_sid):
        assert secret not in r.text
    assert "style=" not in r.text                                       # the policy would drop inline styles


def test_made_up_names_are_used_when_recording(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    t = client.get("/").text
    assert "Nvidia" not in t and "Tesla" not in t and "Summit Chips" in t


def test_the_drawing_has_words_for_people_who_cannot_see_it(client):
    t = client.get("/").text
    assert 'role="img"' in t and "aria-label" in t


def test_browser_calls_are_offered_only_when_they_work(client, monkeypatch):
    assert "Call from this browser" not in client.get("/").text            # not set up in tests
    s = get_settings()
    for k, v in (("twilio_api_key_sid", "SK" + "1" * 32), ("twilio_api_key_secret", "x"), ("twilio_twiml_app_sid", "AP" + "2" * 32)):
        monkeypatch.setattr(s, k, v)
    assert "Call from this browser" in client.get("/").text
