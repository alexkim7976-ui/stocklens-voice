"""R10: measured numbers in the README. They must be the measured ones: nothing left out, failures counted, and no number at
all before somebody has measured. Written before the code was used."""
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import performance as perf  # noqa: E402


def data(plain=(1400, 1500, 1600, 9000), early=(700, 800, 900, 1000), failed=0, old=(0, 40), new=(1300, 1500)):
    return {"date": "2026-12-29", "commit": "abc1234", "pause_s": 0.5,
            "answers": [{"early": False, "ms": x, "ok": True} for x in plain] + [{"early": True, "ms": x, "ok": True} for x in early]
            + [{"early": False, "ms": None, "ok": False}] * failed,
            "cuts": [{"old_words_ms": o, "ms": n, "ok": True} for o, n in zip(old, new)]}


def test_the_numbers_are_the_measured_ones():
    s = perf.summary(data())
    assert s["plain"] == {"n": 4, "median": 1550, "p95": 9000} and s["early"]["median"] == 850
    assert s["old_words_max"] == 40 and s["new_median"] == 1400 and (s["failed"], s["asked"]) == (0, 10)


def test_failures_are_counted_and_never_averaged_away():
    s = perf.summary(data(failed=3))
    assert (s["failed"], s["asked"], s["plain"]["n"]) == (3, 13, 4)
    assert "**Failures:** 3 of 13" in perf.section(data(failed=3))


def test_the_text_says_what_was_measured_and_what_not():
    t = perf.section(data())
    for part in ("0.70 s sooner", "| 0.85 s | 1.00 s | 4 |", "| 1.55 s | 9.00 s | 4 |", "within 40 ms", "abc1234", "2026-12-29", "Not included: Twilio"):
        assert part in t, part
    assert "no word of the old answer arrived" in perf.section(data(old=(0, 0)))


def test_no_gain_is_not_sold_as_one():
    t = perf.section(data(early=(1500, 1600, 1550, 1540)))
    assert "sooner" not in t and "no clear difference" in t
    assert "sooner" not in perf.section(data(early=(3000, 3100, 3200, 3300)))


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("d", [data(), data(plain=(24_000, 300), early=(200,)), data(plain=(300, 310), early=(100, 90))])
def test_the_chart_shows_every_answer_inside_the_picture(mode, d):
    root = ET.fromstring(perf.chart(d, mode))
    ns = "{http://www.w3.org/2000/svg}"
    dots = root.findall(f"{ns}circle")
    assert len(dots) == sum(a["ok"] for a in d["answers"])
    for c in dots:
        assert perf.LEFT <= float(c.get("cx")) <= perf.W - perf.RIGHT + 0.1
    texts = "".join(root.itertext())
    assert "seconds after the caller's last word" in texts and texts.count("median 0") + texts.count("median 1") >= 2
    assert not re.search(r"<script|href=|url\(", perf.chart(d, mode))


def test_it_replaces_only_its_own_part_of_the_readme(tmp_path):
    (tmp_path / "README.md").write_text(f"before\n{perf.START}\nold\n{perf.END}\nafter\n", encoding="utf-8")
    perf.write(data(), str(tmp_path))
    perf.write(data(failed=1), str(tmp_path))                                # a second time
    text = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert text.startswith("before\n") and text.endswith("\nafter\n") and "old\n" not in text.replace("old answer", "")
    assert text.count(perf.START) == text.count(perf.END) == 1 and "1 of 11" in text
    assert json.loads((tmp_path / "docs" / "performance.json").read_text(encoding="utf-8"))["commit"] == "abc1234"
    assert all((tmp_path / "docs" / f"performance-{m}.svg").exists() for m in ("light", "dark"))


def test_the_readme_has_a_place_for_it_and_no_invented_number():
    text = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    part = text[text.index(perf.START):text.index(perf.END)]
    raw = os.path.join(ROOT, "docs", "performance.json")
    if os.path.exists(raw):                                                  # measured: the README says exactly that
        assert part + perf.END == perf.section(json.load(open(raw, encoding="utf-8")))
    else:
        assert not re.search(r"\d", part.replace(perf.START, ""))


def test_a_command_for_it():
    sh = open(os.path.join(ROOT, "test.sh"), encoding="utf-8").read()
    assert re.search(r"^  report\)\n    \"\$PY\" scripts/wait_deploy.py\n    exec \"\$PY\" scripts/performance.py", sh, re.M)
