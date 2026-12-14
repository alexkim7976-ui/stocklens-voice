# StockLens Voice

A proactive voice agent for market events, built for the **Twilio Voice AI Hackathon (Track 1: The Voice AI Agent)**.
StockLens calls you only for market events you chose to hear about, explains what happened in a few spoken
sentences, and lets you set your next alert by voice.

> **Status: Week 1 of development.** This version has live two-way phone calls (inbound and outbound),
> real-time Gemini streaming over Twilio ConversationRelay, and barge-in handling.
> Market data tools, the alert engine, and the judge web demo arrive in later weeks.
> StockLens shares information only. It never gives investment advice.

## How it works

```
Caller / phone ──► Twilio Programmable Voice ──► POST /voice/incoming  (signed webhook → TwiML)
                         │
                         └─ ConversationRelay (speech-to-text, text-to-speech)
                                   │  wss://…/ws  (signed WebSocket upgrade)
                                   ▼
                     FastAPI  ── CallSession ── Gemini (streaming)
                                   │
                                SQLite (calls, outbound jobs, rate limits)
```

- **Streaming:** Gemini tokens are cleaned for speech (no markdown, no URLs, even when split across chunks)
  and sent to ConversationRelay as they arrive.
- **Barge-in:** every reply belongs to a *generation*. Interrupts and new prompts bump the generation first,
  and a single writer drops tokens from stale generations. History stores only what the caller actually
  heard (`utteranceUntilInterrupt`).
- **Limits:** 5 minutes / 20 turns per call, enforced by an independent timer. Per-caller and global daily
  limits on inbound calls; daily cap on outbound calls.

## Security

| Threat | Mitigation |
|---|---|
| Forged webhooks | `X-Twilio-Signature` validated with the Twilio SDK against `PUBLIC_BASE_URL` + path + query (correct behind proxies) |
| Forged WebSocket connections | Upgrade signature validated against the exact `wss://` URL before `accept()`; `setup` must match a call the server registered and our Account SID |
| Outbound abuse / toll fraud | Week 1: outbound only to `OWNER_PHONE`, protected by a bearer admin token; country allow-list in code (plus Twilio Geo Permissions) |
| Replay of outbound answer URLs | Random one-time job token, atomically claimed |
| Voicemail | Answering machine detection; machines get a short generic message and a hang-up |
| Runaway cost | Call time limit (Twilio `time_limit` and app timer), daily caps |
| Unsafe config | App refuses to start without required settings, or with signature checks disabled in prod |
| Privacy | Phone numbers masked in logs; no call recordings or transcripts stored |

## Run locally (no phone needed)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # fill in values; ENV=dev, SKIP_TWILIO_SIGNATURE=true for the simulator
pytest -q                       # 25 tests, no network needed
uvicorn app.main:app --port 8000
python scripts/ws_simulator.py  # chat with the agent in your terminal
```

`scripts/gemini_smoke.py` checks your Gemini key/model and prints time to first token.

## Deploy

See [SETUP_KO.md](SETUP_KO.md) (Korean, step by step). In short: deploy to Railway (US region, 1 replica,
volume at `/data`), set the variables from `.env.example` with `ENV=prod`, then point your Twilio number's
"A call comes in" webhook to `https://<app>/voice/incoming` (HTTP POST).

## License

MIT
