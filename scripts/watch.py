"""Is the demo still up? Run every half hour by .github/workflows/watch.yml until the judging is over, and by
hand with ./test.sh watch. A failed run makes GitHub email the owner of the repository.

It places no call and asks the model nothing. The log of a public repository is public: it says which part is in
trouble, never the balance, an account number or what Twilio answered.
"""
import datetime
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

UNTIL = datetime.date(2027, 2, 20)            # the winners are announced on February 19
MIN_CREDIT = 10.0
TRIES, WAIT_S = 4, 30                         # a restart takes seconds: only what stays broken is an alarm
NO_ACCOUNT = object()


def _again(check, sleep) -> bool:
    for i in range(TRIES):
        if i:
            sleep(WAIT_S)
        try:
            if check():
                return True
        except Exception:  # noqa: BLE001, S110 - the reason may hold an address or a key, and the log is public
            pass
    return False


def run(base: str, number: str, client, get, say=print, sleep=time.sleep, today: datetime.date | None = None) -> int:
    if (today or datetime.datetime.now(datetime.UTC).date()) > UNTIL:
        say("The judging is over: nothing to watch.")
        return 0
    failed = []

    def result(name: str, ok: bool, good: str, bad: str) -> None:
        say(f"OK    {name:8} {good}" if ok else f"FAIL  {name:8} {bad}")
        if not ok:
            failed.append(name)

    def server() -> bool:
        r = get(f"{base}/readyz", timeout=15)
        return r.status_code == 200 and r.json().get("db") is True
    up = _again(server, sleep)
    result("server", up, "the server and its database answer",
           "no healthy answer for two minutes. Open Railway: is the service running, and is the plan or its credit used up?")
    if up:
        result("pages", _again(lambda: all(get(base + p, timeout=15).status_code == 200 for p in ("/", "/call")), sleep),
               "the first page and the browser call open", "the first page or /call doesn't open")
    if client is NO_ACCOUNT:
        say("SKIP  Twilio   add the TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_NUMBER repository secrets to watch the "
            "number and the credit too")
        return 1 if failed else 0

    def points_here() -> bool:
        found = client.incoming_phone_numbers.list(phone_number=number, limit=1)
        return bool(found) and (found[0].voice_url or "").strip() == f"{base}/voice/incoming"
    result("number", _again(points_here, sleep), "the demo number leads to the server",
           "the demo number is gone, doesn't lead to the server, or Twilio can't be asked. Run ./test.sh verify")
    result("credit", _again(lambda: client.api.v2010.account.fetch().status == "active"
                            and float(client.api.v2010.account.balance.fetch().balance) >= MIN_CREDIT, sleep),
           "the Twilio account is active and has credit",
           f"the Twilio account is not active or has under {MIN_CREDIT:.0f} dollars left. Top it up in the Twilio Console")
    return 1 if failed else 0


def main() -> None:
    import httpx
    from live_call import DEFAULT_BASE, parse_env
    from twilio.http.http_client import TwilioHttpClient
    from twilio.rest import Client
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**parse_env(os.path.join(root, ".env")), **{k: v for k, v in os.environ.items() if v}}
    sid, token = env.get("TWILIO_ACCOUNT_SID"), env.get("TWILIO_AUTH_TOKEN")
    client = Client(sid, token, http_client=TwilioHttpClient(timeout=15)) if sid and token else NO_ACCOUNT
    base = (env.get("LIVE_BASE") or DEFAULT_BASE).rstrip("/")
    sys.exit(run(base, env.get("TWILIO_NUMBER", ""), client, httpx.get))


if __name__ == "__main__":
    main()
