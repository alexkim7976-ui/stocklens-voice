#!/usr/bin/env bash
# StockLens Voice — Twilio / Railway setup from the terminal.
#
# Usage (run from the project folder that has .env):
#   ./twilio_setup.sh                    # check only (changes nothing)
#   ./twilio_setup.sh --apply            # set webhook + geo permissions
#   ./twilio_setup.sh --apply --railway  # also push the 3 TWILIO_* vars to Railway
#   ./twilio_setup.sh --verify-signature # signed test POST to Railway: is the token right?
#
# Needs: curl, jq, openssl. --railway needs the Railway CLI, logged in and linked.

set -euo pipefail

ENV_FILE="${ENV_FILE:-.env}"
WEBHOOK_URL="${WEBHOOK_URL:-https://stocklens-voice-production.up.railway.app/voice/incoming}"
GEO_COUNTRIES="${GEO_COUNTRIES:-US KR}"

APPLY=0; RAILWAY=0; VERIFY=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --railway) RAILWAY=1 ;;
    --verify-signature) VERIFY=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

ok()   { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; }
info() { printf '  \033[36m....\033[0m %s\n' "$*"; }
man()  { printf '  \033[33mMANUAL\033[0m %s\n' "$*"; }

for bin in curl jq openssl; do
  command -v "$bin" >/dev/null || { echo "missing: $bin" >&2; exit 1; }
done

[ -f "$ENV_FILE" ] || { echo "no $ENV_FILE here" >&2; exit 1; }
getenv() {
  grep -E "^[[:space:]]*(export[[:space:]]+)?$1=" "$ENV_FILE" | tail -n1 \
    | sed -E "s/^[[:space:]]*(export[[:space:]]+)?$1=//; s/^['\"]//; s/['\"][[:space:]]*$//"
}
SID="$(getenv TWILIO_ACCOUNT_SID)"
TOKEN="$(getenv TWILIO_AUTH_TOKEN)"
NUMBER="$(getenv TWILIO_NUMBER)"
NUMBER="${NUMBER:-+15187494251}"
[ -n "$SID" ] && [ -n "$TOKEN" ] || { echo "TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN missing in $ENV_FILE" >&2; exit 1; }

API="https://api.twilio.com/2010-04-01/Accounts/$SID"
VOICE="https://voice.twilio.com/v1"
tw() { curl -sS --fail-with-body -u "$SID:$TOKEN" "$@"; }

echo "== Account"
acct="$(tw "$API.json")" || { bad "credentials rejected"; echo "$acct"; exit 1; }
ok "$(jq -r '"\(.friendly_name) (\(.status))"' <<<"$acct")"

echo "== Webhook for $NUMBER"
num="$(tw -G "$API/IncomingPhoneNumbers.json" --data-urlencode "PhoneNumber=$NUMBER")"
PN="$(jq -r '.incoming_phone_numbers[0].sid // empty' <<<"$num")"
[ -n "$PN" ] || { bad "$NUMBER is not in this account"; exit 1; }
cur_url="$(jq -r '.incoming_phone_numbers[0].voice_url // ""' <<<"$num")"
cur_method="$(jq -r '.incoming_phone_numbers[0].voice_method // ""' <<<"$num")"
if [ "$cur_url" = "$WEBHOOK_URL" ] && [ "$cur_method" = "POST" ]; then
  ok "voice_url = $cur_url (POST)"
elif [ $APPLY = 1 ]; then
  tw -X POST "$API/IncomingPhoneNumbers/$PN.json" \
    --data-urlencode "VoiceUrl=$WEBHOOK_URL" -d VoiceMethod=POST >/dev/null
  ok "set voice_url = $WEBHOOK_URL (POST)"
else
  bad "voice_url = '${cur_url:-<empty>}' ($cur_method) — run with --apply"
fi

echo "== Geo permissions"
for iso in $GEO_COUNTRIES; do
  c="$(tw "$VOICE/DialingPermissions/Countries/$iso")"
  name="$(jq -r .name <<<"$c")"
  if [ "$(jq -r .low_risk_numbers_enabled <<<"$c")" = "true" ]; then
    ok "$iso $name enabled"
  elif [ $APPLY = 1 ]; then
    hs="$(jq -r .high_risk_special_numbers_enabled <<<"$c")"
    ht="$(jq -r .high_risk_tollfraud_numbers_enabled <<<"$c")"
    req="$(jq -nc --arg i "$iso" --arg hs "$hs" --arg ht "$ht" \
      '[{iso_code:$i, low_risk_numbers_enabled:"true",
         high_risk_special_numbers_enabled:$hs, high_risk_tollfraud_numbers_enabled:$ht}]')"
    tw -X POST "$VOICE/DialingPermissions/BulkCountryUpdates" --data-urlencode "UpdateRequest=$req" >/dev/null
    ok "$iso $name enabled now"
  else
    bad "$iso $name disabled — run with --apply"
  fi
done

echo "== AI/ML Features Addendum"
man "console only: Voice → Settings → General → Privacy & Security (accepted 2026-12-18)"

if [ $RAILWAY = 1 ]; then
  echo "== Railway variables"
  command -v railway >/dev/null || { bad "railway CLI not installed (npm i -g @railway/cli)"; exit 1; }
  railway variables \
    --set "TWILIO_ACCOUNT_SID=$SID" \
    --set "TWILIO_AUTH_TOKEN=$TOKEN" \
    --set "TWILIO_NUMBER=$NUMBER" >/dev/null
  ok "TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / TWILIO_NUMBER set (Railway redeploys)"
fi

if [ $VERIFY = 1 ]; then
  echo "== Signature check against $WEBHOOK_URL"
  info "sends one fake signed 'incoming call' POST (no real call is placed)"
  params=(AccountSid "$SID" CallSid "CA00000000000000000000000000000000"
          From "+15005550006" To "$NUMBER" CallStatus ringing Direction inbound)
  data="$WEBHOOK_URL"; form=()
  for kv in $(for ((i=0; i<${#params[@]}; i+=2)); do echo "${params[i]}"; done | sort); do
    for ((i=0; i<${#params[@]}; i+=2)); do
      if [ "${params[i]}" = "$kv" ]; then
        data+="$kv${params[i+1]}"; form+=(--data-urlencode "$kv=${params[i+1]}")
      fi
    done
  done
  sig="$(printf '%s' "$data" | openssl dgst -sha1 -hmac "$TOKEN" -binary | base64)"
  code="$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$WEBHOOK_URL" \
           -H "X-Twilio-Signature: $sig" "${form[@]}")"
  case "$code" in
    401|403) bad "HTTP $code — server rejected the signature: Railway TWILIO_AUTH_TOKEN ≠ .env" ;;
    000)     bad "server not reachable" ;;
    *)       ok "HTTP $code — signature accepted (token matches)" ;;
  esac
fi
