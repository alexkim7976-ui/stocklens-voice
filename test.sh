#!/usr/bin/env bash
# StockLens Voice test runner. No phone needed for any of these.
#
#   ./test.sh unit                 fast pytest suite (fake LLM, fake Twilio)        ~10 s
#   ./test.sh tdd [pytest args]    TDD loop: re-runs on every save, last failure first
#   ./test.sh new <name>           TDD step 1: create tests/test_<name>.py with a red test
#   ./test.sh e2e                  real server + simulated Twilio, full call flows   ~1 min
#   ./test.sh attack               attack a private copy of the server on this computer; lists what got through   ~30 s
#   ./test.sh design               play every rule of docs/design-practice-mistake-receipt.md on a local call and compare   ~40 s
#   ./test.sh load [calls]         many calls at the same moment: slower? mixed up? dropped? (default 30)          ~20 s
#   ./test.sh regression           unit + e2e, compared with the saved baseline
#   ./test.sh baseline             accept current results as the new baseline
#   ./test.sh live                 talk to the DEPLOYED server as Twilio would (real Gemini)
#   ./test.sh talk                 real conversations with the real model, and tricks; both sides in reports/   ~4 min
#   ./test.sh accept               one numbered test case per feature on the DEPLOYED server; report in reports/
#   ./test.sh quality              ask the DEPLOYED server 30 questions and score the answers
#   ./test.sh watch                is the demo up, does the number lead to it, is there credit? (GitHub runs it every 30 min)
#   ./test.sh speed                measure the first word on the DEPLOYED server, with and without the early answer
#   ./test.sh report               measure first words, cutting in and failures on the DEPLOYED server; writes a chart into README.md
#   ./test.sh thinking             compare Gemini thinking settings for speed and empty replies (key from .env)
#   ./test.sh verify [--call test|briefing]   check the deployment from outside; report in reports/
#   (live, accept, quality and verify stop if your newest commit is not pushed, and wait for Railway to deploy it; NO_WAIT=1 skips that)
#   ./test.sh all                  regression, then live
set -euo pipefail
cd "$(dirname "$0")"

if [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then PY="$VIRTUAL_ENV/bin/python"
elif [ -x .venv/bin/python ]; then PY=.venv/bin/python
else PY=python3; fi

cmd="${1:-unit}"; shift || true
case "$cmd" in
  unit)
    exec "$PY" -m pytest -q "$@" ;;

  tdd)
    # --ff: failures from the last run go first; -x: stop at the first failure (red → green).
    run="$PY -m pytest -q --ff -x --no-header $*"
    if "$PY" -c "import watchfiles" 2>/dev/null; then
      echo "TDD: watching app/ tests/ scripts/ — save a file to re-run. Ctrl-C to stop."
      exec "$PY" -m watchfiles --filter python "$run" app tests scripts
    fi
    echo "TDD (polling, install watchfiles for instant re-runs). Ctrl-C to stop."
    last=""
    while true; do
      now="$(find app tests scripts -name '*.py' -newer .git/HEAD -exec stat -f '%m %N' {} + 2>/dev/null \
             || find app tests scripts -name '*.py' -exec stat -c '%Y %n' {} +)"
      now="$(echo "$now" | sort | md5sum 2>/dev/null || echo "$now" | sort | md5)"
      if [ "$now" != "$last" ]; then clear; $run || true; last="$now"; fi
      sleep 1
    done ;;

  new)
    name="${1:?usage: ./test.sh new <name>   e.g. ./test.sh new korean_owner_phone}"
    f="tests/test_${name}.py"
    [ -e "$f" ] && { echo "$f already exists"; exit 1; }
    cat > "$f" <<PYEOF
"""${name}: write the test first, watch it fail, then write the code."""
from tests.conftest import post_signed  # noqa: F401  (signed Twilio webhooks)


def test_${name}(client, app):
    # Arrange: app.state.llm / app.state.twilio are fakes (see tests/conftest.py)
    # Act:     r = post_signed(client, "/voice/incoming", {"CallSid": "CA1", "AccountSid": ..., "From": "+1..."})
    # Assert:  what the caller should get
    assert False, "write the behaviour you want, then make it pass"
PYEOF
    echo "created $f — now run: ./test.sh tdd $f" ;;

  e2e)
    exec "$PY" scripts/e2e_fake_phone.py ;;

  attack)
    exec "$PY" scripts/attack_local.py ;;

  design)
    exec "$PY" scripts/check_design.py ;;

  load)
    exec "$PY" scripts/crowd_check.py "$@" ;;

  regression)
    exec "$PY" scripts/regression.py ;;

  baseline)
    exec "$PY" scripts/regression.py --update ;;

  live)
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/live_call.py "$@" ;;

  accept)
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/acceptance.py "$@" ;;

  talk)
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/talk.py ;;

  quality)
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/quality_eval.py "$@" ;;

  watch)
    exec "$PY" scripts/watch.py ;;

  speed)
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/speed_check.py ;;

  report)
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/performance.py ;;

  thinking)
    exec "$PY" scripts/thinking_check.py ;;

  verify)
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/verify_deploy.py "$@" ;;

  all)
    "$PY" scripts/regression.py
    "$PY" scripts/wait_deploy.py
    exec "$PY" scripts/live_call.py ;;

  *)
    sed -n '2,21p' "$0"; exit 2 ;;
esac
