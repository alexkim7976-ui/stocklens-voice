"""L6: the crowd test itself: it must notice each kind of trouble, and a small crowd must pass."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALONE = {"calls": 1, "answers": 4, "p50": 0.45, "p95": 0.45, "slowest": 0.45, "wrong": 0, "dropped": []}


def verdict(**changes):
    code = ("import sys; sys.path.insert(0,'scripts'); from crowd_check import verdict; "
            f"print(verdict({ALONE!r}, {{**{ALONE!r}, 'calls': 10, 'answers': 40, **{changes!r}}}))")
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True).stdout.strip().splitlines()[-1]


def test_it_notices_every_kind_of_trouble():
    assert verdict() == "[]"
    assert "dropped" in verdict(dropped=["TimeoutError"])
    assert "wrong caller" in verdict(wrong=1)
    assert "instead of 40" in verdict(answers=39)
    assert "longer in a crowd" in verdict(p95=1.2)


def test_eight_people_at_once():
    p = subprocess.run([sys.executable, "scripts/crowd_check.py", "8"], cwd=ROOT, capture_output=True, text=True, timeout=50,
                       env={**os.environ})
    assert p.returncode == 0 and "PASS" in p.stdout, p.stdout[-800:] + p.stderr[-800:]
