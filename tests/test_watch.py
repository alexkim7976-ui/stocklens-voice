"""Q5: during the judging weeks nobody sits next to the server. A small check every half hour: is it up, does the
number still point at it, is there credit left. A failed run makes GitHub send the owner an email. The log is
public, so it never holds the balance, a key or an account number. Written before the code."""
import datetime
import os
import re
import sys
from types import SimpleNamespace as N

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import watch  # noqa: E402

BASE = "https://example.test"
SID, TOKEN = "AC" + "3" * 32, "t0ken" * 6


class Web:
    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    def get(self, url, timeout):
        path = url.removeprefix(BASE) or "/"
        self.asked.append(path)
        a = self.answers.get(path.strip("/") or "home", 200)
        a = a.pop(0) if isinstance(a, list) else a
        if isinstance(a, Exception):
            raise a
        return N(status_code=a, json=lambda: {"db": a == 200, "ok": True})


def account(balance="25.10", url=f"{BASE}/voice/incoming", numbers=1, error=None, status="active"):
    def fetch():
        if error:
            raise error
        return N(balance=balance, currency="USD")
    nums = [N(voice_url=url, voice_method="POST", capabilities={"voice": True})] * numbers
    api = N(v2010=N(account=N(balance=N(fetch=fetch), fetch=lambda: N(status=status))))
    return N(api=api, incoming_phone_numbers=N(list=lambda **k: nums))


def run(web=None, client=None, **kw):
    said, slept = [], []
    code = watch.run(BASE, "+15187494251", client or account(), (web or Web()).get, said.append, slept.append, **kw)
    return code, "\n".join(said), slept


def test_all_is_well():
    code, said, slept = run()
    assert code == 0 and slept == [] and "OK" in said and "FAIL" not in said
    for part in ("server", "pages", "number", "credit"):
        assert part in said


def test_one_bad_moment_is_not_an_alarm():
    web = Web(readyz=[httpx.ConnectTimeout("t"), 502, 200])
    code, said, slept = run(web)
    assert code == 0 and len(slept) == 2


@pytest.mark.parametrize("bad", [502, 503, httpx.ConnectError("no")])
def test_a_server_that_stays_down_is(bad):
    code, said, slept = run(Web(readyz=bad))
    assert code == 1 and "FAIL  server" in said and "Railway" in said and sum(slept) >= 60


def test_low_credit_is_an_alarm_and_the_amount_stays_out_of_the_log():
    code, said, _ = run(client=account(balance="7.42"))
    assert code == 1 and "FAIL  credit" in said and "7.42" not in said and "7" not in re.findall(r"credit.*", said)[0].split("under")[0]
    assert "25.10" not in run()[1]


def test_a_suspended_account_and_a_moved_number():
    assert run(client=account(status="suspended"))[0] == 1
    code, said, _ = run(client=account(url="https://demo.twilio.com/welcome"))
    assert code == 1 and "FAIL  number" in said and "demo.twilio.com" not in said
    assert run(client=account(numbers=0))[0] == 1


def test_twilio_being_unreachable_says_so_without_details():
    code, said, _ = run(client=account(error=RuntimeError(f"401 {SID} {TOKEN}")))
    assert code == 1 and SID not in said and TOKEN not in said


def test_every_problem_is_listed_not_only_the_first():
    code, said, _ = run(Web(readyz=502), account(balance="1"))
    assert "FAIL  server" in said and "FAIL  credit" in said


def test_after_the_judging_it_rests():
    web = Web(readyz=502)
    code, said, _ = run(web, today=datetime.date(2027, 2, 21))
    assert code == 0 and web.asked == [] and "over" in said
    assert run(Web(readyz=502), today=datetime.date(2027, 2, 16))[0] == 1


def test_without_the_secrets_it_still_watches_the_server():
    code, said, _ = run(client=watch.NO_ACCOUNT)
    assert code == 0 and "SKIP" in said
    assert run(Web(readyz=502), client=watch.NO_ACCOUNT)[0] == 1


def test_it_asks_for_nothing_that_costs_money_or_counts_as_a_call():
    web = Web()
    run(web)
    assert set(web.asked) <= {"/readyz", "/", "/call", "/status.json"}


def test_the_workflow():
    text = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "watch.yml"), encoding="utf-8").read()
    assert re.search(r'cron: "\d+,\d+ \* \* \* \*"', text) and "workflow_dispatch" in text and "contents: read" in text
    assert not re.search(r"cron: \"0,30 ", text)                              # the busiest minutes are the least reliable
    assert all(re.search(r"@[0-9a-f]{40}", line) for line in text.splitlines() if "uses:" in line)
    assert "--require-hashes" in text and "scripts/watch.py" in text
    steps = text.split("- name:")
    assert all("secrets.TWILIO_AUTH_TOKEN" not in s for s in steps if "watch.py" not in s)


def test_a_command_for_it():
    sh = open(os.path.join(os.path.dirname(__file__), "..", "test.sh"), encoding="utf-8").read()
    assert re.search(r"^  watch\)", sh, re.M)
