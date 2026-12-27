"""./test.sh verify, live and quality wait for Railway to finish deploying the pushed commit, so a
test never runs against the old version or gets cut off by the restart. Written before the code."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from wait_deploy import wait  # noqa: E402

NEW, OLD = "f833869" + "0" * 33, "029b32b" + "0" * 33


class World:
    def __init__(self, *versions):
        self.versions, self.now, self.said = list(versions), 0.0, []

    def version(self):
        v = self.versions.pop(0) if len(self.versions) > 1 else self.versions[0]
        if isinstance(v, Exception):
            raise v
        return v

    def sleep(self, s):
        self.now += s

    def run(self, head=NEW, pushed=NEW, **kw):
        return wait(self.version, head, pushed, sleep=self.sleep, clock=lambda: self.now, say=self.said.append, **kw)


def test_it_waits_through_the_old_version_and_the_restart():
    w = World(OLD, OLD, ConnectionError("restarting"), NEW)
    assert w.run() is True and w.now > 0
    assert any("029b32b" in s and "f833869" in s for s in w.said) and "live" in w.said[-1]


def test_no_delay_when_it_is_already_there():
    w = World(NEW)
    assert w.run() is True and w.now == 0


def test_after_a_switch_it_must_answer_twice_in_a_row():
    w = World(OLD, NEW, OLD, NEW, NEW)                   # both versions answer for a moment
    assert w.run() is True and len(w.versions) == 1


def test_a_deploy_that_never_arrives_stops_with_the_reason():
    w = World(OLD)
    assert w.run(timeout=60) is False
    assert 60 <= w.now < 90 and "Railway" in w.said[-1]


def test_an_unpushed_commit_stops_the_run_at_once():
    """New checks against the old server fail for no reason (it happened on December 28: 4 false alarms)."""
    w = World(OLD)
    assert w.run(head=NEW, pushed=OLD) is False and w.now == 0
    assert "git push" in w.said[0] and "f833869" in w.said[0] and "NO_WAIT=1" in w.said[0]


def test_every_check_of_the_real_server_goes_through_it():
    import re
    sh = open(os.path.join(os.path.dirname(__file__), "..", "test.sh"), encoding="utf-8").read()
    for name in ("live", "accept", "quality", "verify"):
        block = re.search(rf"^  {name}\)(.*?);;", sh, re.S | re.M).group(1)
        assert "wait_deploy.py" in block, name


def test_no_git_or_an_unknown_version_does_not_block():
    assert World(OLD).run(head=None) is True
    w = World("unknown")
    assert w.run() is True and w.now == 0
