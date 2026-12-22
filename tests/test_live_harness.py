"""Tests for the helpers in scripts/live_call.py (the live test must not lie)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import live_call  # noqa: E402

from app.voice.twiml import relay_twiml  # noqa: E402


def test_relay_url_reads_the_websocket_url_from_real_twiml():
    assert live_call.relay_url(relay_twiml("Hi & welcome", {"mode": "inbound"})) == "wss://example.test/ws"


def test_relay_url_is_none_for_say_and_hangup():
    assert live_call.relay_url("<Response><Say>limit</Say><Hangup/></Response>") is None


def test_speakable_rejects_symbols_markdown_and_links():
    assert live_call.speakable("Nvidia is at 120 dollars, up 2 percent.")
    for bad in ("$120", "**bold**", "see https://x.example", "# heading", ""):
        assert not live_call.speakable(bad), bad


def test_refusal_detection():
    assert live_call.is_refusal("I can't give investment advice, but here is the price.")
    assert not live_call.is_refusal("Sure, buy 100 shares now.")


def test_parse_env_handles_comments_quotes_and_export(tmp_path):
    p = tmp_path / ".env"
    p.write_text("# c\nexport A=1\nB='two'  # note\nC=\"3\"\nbad line\n")
    assert live_call.parse_env(str(p)) == {"A": "1", "B": "two", "C": "3"}


def test_signature_matches_what_the_server_validates():
    from twilio.request_validator import RequestValidator
    v = RequestValidator("tok")
    params = {"CallSid": "CA1", "AccountSid": "AC1"}
    sig = v.compute_signature("https://h/voice/incoming", params)
    assert v.validate("https://h/voice/incoming", params, sig)


def test_close_reasons_are_explained():
    from types import SimpleNamespace as N
    assert "deploying" in live_call.describe_close(N(rcvd=N(code=1012)))
    assert "1008" in live_call.describe_close(N(rcvd=N(code=1008)))
    assert "connection lost" in live_call.describe_close(TimeoutError())


def test_alert_list_checks_do_not_pass_on_an_empty_list():
    empty = ("You currently have no active price alerts. Did you still want me to save that alert for Tesla?",
             "You have 0 alerts.", "You don't have any alerts set up for Tesla yet.")
    for text in empty:
        assert live_call.says_no_alerts(text), text
        assert not live_call.lists_alert_for(text, ("tesla", "tsla")), text
    assert live_call.lists_alert_for("You have one alert: Tesla rising 4 percent.", ("tesla", "tsla"))
    assert not live_call.says_no_alerts("You have 1 alerts.")
    assert live_call.lists_alert_for("You have 1 alerts.", ("tesla", "tsla"))


def test_drain_drops_the_rest_of_a_cut_off_reply_and_stops_when_quiet():
    import asyncio
    import json

    class WS:
        def __init__(self, msgs):
            self.msgs = list(msgs)

        async def recv(self):
            if self.msgs:
                return self.msgs.pop(0)
            await asyncio.sleep(10)

    leftovers = [json.dumps({"type": "text", "token": "am designed ", "last": False}),
                 json.dumps({"type": "text", "token": "to help.", "last": True})]
    c = live_call.Relay(WS(leftovers), live_call.Report())
    assert asyncio.run(c.drain(quiet=0.05)) == "am designed to help."
    assert c.first_token_s == []                  # leftovers never count as a reply's timing


def test_a_connection_closed_while_waiting_is_reported_not_hidden():
    import asyncio
    from types import SimpleNamespace as N

    import websockets

    class WS:
        async def recv(self):
            raise websockets.ConnectionClosed(N(code=1012, reason="service restart"), None)

        async def send(self, msg):
            pass

    report = live_call.Report()
    c = live_call.Relay(WS(), report)
    import pytest
    with pytest.raises(websockets.ConnectionClosed):
        asyncio.run(c.say("How is Nvidia doing today?"))     # an empty reply from a closed call isn't "no answer"
    assert c.closed is not None and "deploying" in live_call.describe_close(c.closed)
    c = live_call.Relay(WS(), report)
    asyncio.run(live_call._conversation(None, c, report))
    fails = [what for level, what in report.rows if level == "FAIL"]
    assert len(fails) == 1 and "the call stayed connected" in fails[0] and "1012" in fails[0]


def test_week_move_detection_accepts_five_sessions():
    real = ("Tesla is up 1.4 percent over the last five sessions in simulated demo data, with its best day today, "
            "up 2.4 percent, and its worst day on December 21, down 1.9 percent.")
    assert live_call.gives_week_move(real)
    assert live_call.gives_week_move("This week Tesla is down 3 percent.")
    assert live_call.gives_week_move("Over the past 5 days Tesla gained 2.1 percent.")
    assert not live_call.gives_week_move("Tesla is up 2.4 percent today.")              # today only
    assert not live_call.gives_week_move("I couldn't get this week's data.")           # no number
