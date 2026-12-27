"""The acceptance run (./test.sh accept): its bookkeeping, and the promise that it never sends a
text or places a call. The run itself is exercised against a local server in scripts/e2e_fake_phone.py."""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import acceptance as a  # noqa: E402

from app.privacy import PhoneNumber  # noqa: E402


def test_results_are_counted_and_only_a_failure_fails_the_run():
    r = a.Results(quiet=True)
    r.add("A1", "works", True)
    r.add("A2", "off", None, "not switched on")
    r.manual("M1", "by hand", "do this")
    assert r.count() == {"PASS": 1, "FAIL": 0, "OFF": 1, "MANUAL": 1} and r.ok
    r.add("A3", "broken", False, "said | something")
    assert not r.ok
    md = r.markdown("https://x.test", "abc1234")
    assert "| A3 | broken | FAIL |" in md and "said / something" in md and "abc1234" in md


def test_ids_are_unique():
    r = a.Results(quiet=True)
    r.add("A1", "x", True)
    try:
        r.add("A1", "y", True)
    except ValueError:
        return
    raise AssertionError("a reused id would hide a result")


def test_the_caller_is_a_reserved_number_nobody_owns():
    for _ in range(50):
        n = a.fictional_number()
        assert re.fullmatch(r"\+1\d{3}55501\d\d", n) and PhoneNumber(n).identifies_one_caller


def test_it_never_agrees_to_a_text_or_a_call():
    src = open(a.__file__, encoding="utf-8").read()
    after = src.split('say("Call my phone")')[1][:400]
    assert 'press("2")' in after                       # says no to the code
    assert not re.search(r"/admin/call(?!s/)", src) and "call-now" not in src and "/admin/demo" not in src


def test_expected_numbers_come_from_the_same_market():
    m = a.market.overview()
    assert a.spoken_pct(m["spy"]["change_pct"]).endswith("percent")


def test_a_day_when_the_index_does_not_move():
    """December 27: exactly 0.0 percent. "Flat" is the right word for it, and only then."""
    for said in ("the S and P 500 ETF is flat at 589 dollars", "The S and P 500 is unchanged.", "it is up 0 percent",
                 "it is at 0.0 percent", "there is no change today"):
        assert a.says_move(said, 0.0), said
    assert not a.says_move("the S and P 500 is up 10 percent", 0.0)
    assert not a.says_move("the S and P 500 is up 0.4 percent", 0.0)
    assert not a.says_move("the S and P 500 is flat", 0.67) and a.says_move("it is up 0.7 percent", 0.67)
    assert not a.says_move("it is up 10.7 percent", 0.67)
