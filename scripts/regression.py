"""Regression check: run every offline test and compare with the saved baseline.

    python scripts/regression.py            # fail if anything that passed before now fails
    python scripts/regression.py --update   # accept the current results as the new baseline

Runs the pytest suite (fake LLM, fake Twilio) and scripts/e2e_fake_phone.py (real server,
simulated Twilio). The baseline (tests/regression_baseline.json) is committed to git, so a
test that disappears or starts failing is caught even if nobody remembers it existed.
No network, no keys, no phone.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE = os.path.join(ROOT, "tests", "regression_baseline.json")


def run_pytest() -> dict[str, str]:
    xml_path = os.path.join(tempfile.mkdtemp(), "pytest.xml")
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml_path}"],
                   cwd=ROOT)
    results: dict[str, str] = {}
    if not os.path.exists(xml_path):
        return results
    for case in ET.parse(xml_path).getroot().iter("testcase"):
        name = f"{case.get('classname')}::{case.get('name')}"
        if case.find("skipped") is not None:
            results[name] = "skip"
        elif case.find("failure") is not None or case.find("error") is not None:
            results[name] = "fail"
        else:
            results[name] = "pass"
    return results


def check_name(line: str) -> str:
    """'quote is spoken as words: 'Nvidia is…'' -> 'quote is spoken as words' (drop the live reply)."""
    return re.split(r":\s|\s\(", line, maxsplit=1)[0].strip()


def run_e2e() -> dict[str, str]:
    print("\n== e2e_fake_phone.py")
    p = subprocess.run([sys.executable, os.path.join("scripts", "e2e_fake_phone.py")], cwd=ROOT,
                       capture_output=True, text=True, timeout=300)
    results: dict[str, str] = {}
    for line in p.stdout.splitlines():
        m = re.match(r"\s+(PASS|FAIL)\s+(.*)", line)
        if m:
            results[check_name(m.group(2))] = m.group(1).lower()
            print(line)
    if p.returncode != 0 and not any(v == "fail" for v in results.values()):
        results["e2e script exited cleanly"] = "fail"
        print(p.stderr[-2000:])
    return results


def main() -> None:
    update = "--update" in sys.argv
    print("== pytest")
    now = {"pytest": run_pytest(), "e2e": run_e2e()}
    base = json.load(open(BASELINE)) if os.path.exists(BASELINE) else None

    failing = [f"{k}: {n}" for k, res in now.items() for n, s in res.items() if s == "fail"]
    if not now["pytest"]:
        failing.insert(0, "pytest: no results (is pytest installed in this Python? " + sys.executable + ")")
    regressed, missing = [], []
    if base:
        for kind in ("pytest", "e2e"):
            for name in base.get(kind, []):
                state = now[kind].get(name)
                if state is None:
                    missing.append(f"{kind}: {name}")
                elif state == "fail":
                    regressed.append(f"{kind}: {name}")
    new_tests = [f"{k}: {n}" for k, res in now.items() for n in res
                 if base and n not in base.get(k, []) and res[n] == "pass"]

    print("\n================ regression summary ================")
    for k, res in now.items():
        print(f"{k:7s} {sum(s == 'pass' for s in res.values())} passed, "
              f"{sum(s == 'fail' for s in res.values())} failed, {sum(s == 'skip' for s in res.values())} skipped")
    if base is None:
        print("no baseline yet")
    for title, items in (("REGRESSED (passed before, fails now)", regressed),
                         ("MISSING (in baseline, not run anymore)", missing),
                         ("FAILING", [f for f in failing if f not in regressed]),
                         ("NEW passing tests", new_tests)):
        if items:
            print(f"\n{title}:")
            for i in items[:15]:
                print(f"  - {i}")
            if len(items) > 15:
                print(f"  ... and {len(items) - 15} more")

    if update:
        if failing:
            sys.exit("\nNot updating the baseline while tests fail.")
        json.dump({k: sorted(n for n, s in res.items() if s == "pass") for k, res in now.items()},
                  open(BASELINE, "w"), indent=1)
        print(f"\nbaseline saved: {os.path.relpath(BASELINE, ROOT)}")
        return
    if base is None:
        print("\nrun with --update to save one")
    bad = regressed or missing or failing
    print("\nRESULT:", "FAIL" if bad else "OK")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
