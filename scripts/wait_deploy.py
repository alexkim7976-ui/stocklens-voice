"""Wait until the deployed server runs the commit you pushed. ./test.sh verify, live and quality
call this first: during a deploy the old version still answers, and the restart cuts calls off.

Skipped in CI. To test whatever is deployed right now: NO_WAIT=1 ./test.sh live
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TIMEOUT_S, POLL_S = 420, 5


def wait(version, head, pushed, timeout=TIMEOUT_S, sleep=time.sleep, clock=time.monotonic, say=print) -> bool:
    """`version()` returns the commit the server runs, or raises while it can't be reached.
    False when the newest commit isn't pushed, or never went live."""
    if not head:
        return True
    if pushed and pushed != head:
        say(f"STOP: your latest commit {head[:7]} is not on GitHub yet, so the server still runs an older version.\n"
            "Run this first:\n\n  git push\n\nThen run the same command again. "
            "(To test the older version anyway, put NO_WAIT=1 in front.)")
        return False
    start, waited, streak, running = clock(), False, 0, None
    while True:
        try:
            running = version()
        except Exception:  # noqa: BLE001 - restarting
            running = None
        if running == "unknown":
            return True
        streak = streak + 1 if running == head else 0
        if streak and (not waited or streak >= 2):        # during the switch both versions may answer
            if waited:
                say(f"{head[:7]} is live after {round(clock() - start)} s.\n")
            return True
        if clock() - start >= timeout:
            say(f"{head[:7]} did not go live in {timeout // 60 or 1} min (the server runs {(running or 'nothing')[:7]}). "
                "Open the deployment in Railway: it probably failed, and its log says why.")
            return False
        if not waited:
            say(f"Railway is deploying: the server runs {(running or 'nothing')[:7]}, waiting for {head[:7]}...")
            waited = True
        sleep(POLL_S)


def _git(*args) -> str | None:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def main() -> None:
    if os.environ.get("CI") or os.environ.get("NO_WAIT"):
        return
    import httpx
    from live_call import DEFAULT_BASE, parse_env
    env = {**parse_env(os.path.join(ROOT, ".env")), **os.environ}
    base = (env.get("VERIFY_BASE") or env.get("LIVE_BASE") or DEFAULT_BASE).rstrip("/")

    def version() -> str:
        r = httpx.get(f"{base}/version", timeout=10)
        r.raise_for_status()
        return r.json().get("commit") or "unknown"
    if not wait(version, _git("rev-parse", "HEAD"), _git("rev-parse", "@{u}")):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
