# StockLens Voice

**A phone agent for market events.** Call it to ask how a stock is doing, why it moved, and how it
compares with the market. Set a price alert by voice, and when the alert fires, StockLens calls you back
and explains what happened.

Built for the **Twilio Voice AI Hackathon (Track 1: The Voice AI Agent)** with Twilio ConversationRelay,
Google Gemini and FastAPI.

> **Demo data is simulated.** Prices, moves and headlines come from a built-in simulated market, and the
> agent says so out loud. StockLens shares information only. It never gives investment advice or predictions.

## Try it

**Call the demo number: `+1 (518) 749-4251`** (US). Things to say:

| You say | What happens |
|---|---|
| "How is Nvidia doing?" | Price and today's move, in one or two spoken sentences |
| "Why did it move?" | Compares the stock with the S&P 500, the Nasdaq 100 and its sector, plus headlines |
| "Alert me if Nvidia drops 5 percent." | The agent reads the alert back and asks "Should I save that?" |
| "Alert me if Nvidia goes above 150 dollars." | A price-level alert. It fires once when the price gets there. A level the price has already passed is refused with the current price |
| "Yes." or press **1** | The server saves it, never the model on its own. Press **2** (or say no) to cancel |
| "What alerts do I have?" | Lists your alerts |
| "Compare Nvidia and AMD." | Both moves today next to each other and the S&P 500, in one answer |
| "When did it start falling?" | How the simulated day went: quiet until a time, then how far in how many minutes |
| "How did Tesla do this week?" | The last five sessions: the week's change and the best and worst day |
| "Change my Nvidia alert to 7 percent." | Edits the alert (percent, price level or direction), with the same yes or press 1 |
| "Don't call me today." / "Pause my Nvidia alert for 2 hours." | Pauses alert calls (and the morning briefing) until then, after a yes. "Resume my alerts" turns them back on |
| "I have 10 shares of Nvidia." then "How's my portfolio?" | Demo holdings: today's simulated value and profit or loss. Arithmetic only, never advice |
| "How is the market today?" | S&P 500, Nasdaq 100 and the strongest and weakest sector |
| "When does Nvidia report?" / "Remind me before earnings." | A simulated earnings date, and a reminder call the day before |
| "Which alerts fired this week?" | The last seven days of your alerts |
| "Alert me if Nvidia falls 3 percent more than the market." | Fires on the gap to the S&P 500, not on a day when everything falls |
| "What if Nvidia drops 10 percent?" | Arithmetic on your demo holdings, never a prediction |
| "What is an ETF?" | A short, reviewed explanation of a common term |
| "Say that again." | The last reply, word for word |
| (on an alert call) "I'm driving, call me back in 10 minutes." | Says when, hangs up, and rings once more with the numbers of that moment |
| (on any call) "Call me again if it drops another 2 percent." | Works out the price from the price now, reads it back, and saves it after your yes |
| (on an alert call) "How do I know it's really you?" | Your two safe words (see below), and what this agent never asks for |
| "How much does Nvidia usually move?" | The typical day and how often 1, 2, 3 and 5 percent were reached in 60 simulated days, to help pick an alert level. Facts, never a recommendation |
| "Speak slower." | The voice itself slows down and says the last answer again. On an alert call it is kept for the next one. "Normal speed" undoes it |
| (on an alert call) "What did I miss?" | Alerts that went off since you last talked, whether the call reached you, and the biggest moves now |
| "Explain that simply." | The last answer again in everyday words, and simple words for the rest of the call |
| "Call my phone." | Real alert calls on your own phone, after a texted code (see below). "Stop calling me" ends them |
| "Did you just call me?" | Whether a call that said it was StockLens really was, if the phone network vouches for your number. Otherwise how to check a call |
| "What can you do?" / "What else?" | Three things to say, chosen by what you haven't tried. After you try one, another follows |
| "Practice a scam call." | It plays a scammer, you answer, and it tells you which signs gave it away. Your answers go nowhere |
| "Make a mistake." | It tries to say a wrong number, give advice or ask for a card number, and you hear its own checks stop it |
| "Give me my receipt." / "Do you record this call?" | What was checked, corrected, saved and kept on this call, counted by the server |
| (on an alert call) "I'm driving." | Offers to call back in 10 minutes, and does it after a yes |
| "Goodbye." | The server says goodbye and ends the call |
| (owner) "Call me tomorrow at 10." | One briefing call at that hour, in the `QUIET_TZ` time zone, which it says out loud |
| (owner) "Keep my answers short." / "Make Tesla my default." | Remembered on the owner's next calls |
| (owner) "Run the Nvidia demo." | Arms the alert demo. After you hang up, the alert call rings within about 30 seconds, once, even in quiet hours |
| "Add Tesla to my watchlist." | Same confirm-before-write as alerts (yes or press 1). The morning briefing covers the owner's watchlist first |
| (owner) type your PIN | Calling from `OWNER_PHONE` offers a keypad PIN (`OWNER_PIN`). Caller ID can be spoofed, so only the PIN unlocks the owner's real alerts |
| "Should I buy it?" | Declines and offers facts instead |

You can interrupt the agent at any time, and it stops mid-sentence.


Each demo call gets its own private guest account, so callers never see each other's alerts.
Alert *calls* go only to the project owner's phone and to phones verified with a texted code (see [Safety](#security-and-safety)).

### For judges

Call the number, say **"judge demo"** (or press **\***) and type the code from the submission's testing instructions.
The agent texts a code to your phone to check it's yours, you hang up, and an alert call reaches you within about 30
seconds. Ask it why the stock moved, or talk over it.

If no text comes, press **#** and you hear the same alert on the call you are on. In a browser (`/call`) that happens
by itself, because there is no phone to call back.

Anyone can also just say **"Show me"**: the same call then plays an alert, with no code and no phone number needed.

## What it does

- **Real-time voice conversation.** Gemini's reply is streamed to Twilio ConversationRelay as it is
  generated, so speech starts before the answer is finished.
- **Barge-in.** When the caller talks over the agent, the reply stops at once. The conversation history keeps
  only the words the caller actually heard.
- **Market tools.** The agent can look up a quote, compare a stock with the market and its sector, read
  headlines, and list, add or delete alerts.
- **Confirm before write.** The model can only *propose* an alert. It is saved only after the caller says yes
  in a later turn, and the server enforces that. The server also checks its own words: a yes counts only if the change was
  really named. If the model prepared an alert but asked "Want the news?", nothing is saved and the change is read out first.
- **Every number is checked before it is spoken.** The prompt asks the model to use only numbers from tools; this makes sure. Between
  the model and the phone, each price and percent is compared with what the tools returned on this call and with today's simulated
  market: the right stock, the right direction, the right amount. A wrong one is never sent. The caller hears the right sentence
  instead, and a change that was read back wrongly is said again in full before a yes can count. Only the words that lead up to a
  number wait for it, so answers start as fast as before. All 112 answers with numbers that the real model gave on test calls pass
  word for word, and changing any single number in them is caught ([design](docs/design-checked-numbers.md), `app/agent/numbers.py`).
- **What the voice promises is enforced, not requested.** It says it never asks for money, a password or a card number, gives no advice,
  and is an AI with simulated prices. A prompt can be talked around, so `app/agent/promises.py` reads the model's words before they are
  sent. Words that would break a promise are not sent, and the promise is said instead. All 220 answers we have from the real model pass
  word for word, and at most a few words of an answer wait for the check. It is a second net, not a wall. Rules by topic know only the
  words they were given: of 28 new sentences written to get past them, 6 were stopped. So "your ..." works the other way round, with a
  short list of what this app may call yours, and that stopped 13 of 15 new ones without touching 189 ordinary answers. What still gets
  through is listed in `tests/test_promises_attacked.py`. The model can't be talked into more than words: it can't save, call or text
  without a yes that the server checks, and it never sees a phone number, a PIN or the safe words.
- **"Did you just call me?"** Safe words prove a call that we place. This is the other direction: someone who got a suspicious call
  dials the number they know and asks. The true answer is told only if the caller ID can't be faked (STIR/SHAKEN level A, or a code or
  PIN typed on this call). Everyone else hears the same words whether we called or not, so nobody can find out who gets our calls.
- **"Practice a scam call."** Safe words help people who know what to look for. This teaches it: a made-up scammer with one of three
  tricks (a code, a gift card, a sure profit) calls, the caller answers, and hears the three signs that gave it away. It is announced
  as practice, "stop" ends it, and it never runs on a call that we placed. The words are fixed and the model takes no part. What the
  caller says is not sent to the model, shown, logged or kept, and neither is how they did.
- **"Make a mistake."** Checks that work are invisible, so this makes them audible: a wrong number, advice to buy or a request for a card
  number goes through the same two checks as the model's words, and what comes out is what you hear. If a check failed, it would say so.
- **The call receipt.** After a browser call the page shows what the server did: numbers checked and corrected, answers stopped, changes
  saved and turned down, time to the first word. "Give me my receipt" says it on any call. Only counts, and no copy stays on the server.
- **Everyday words.** People say "I gotta run", "I'm driving" or "you're breaking up", not a command. 400 such sentences, written
  without looking at the rules, are tests: what each feature must react to, and what must never set one off. "I'm driving" on an alert
  call is answered with an offer to call back.
- **"What can you do?"** Three exact phrases that work, chosen by what this caller hasn't tried. A test runs every suggestion.
- **Keypad answers.** After "Should I save that?", pressing 1 means yes and 2 means no. A key press is
  handled as that turn's answer, so the same consent rules apply as for a spoken yes. Useful in a noisy
  place or when speech recognition mishears.
- **Morning briefing call (optional).** With `BRIEFING_ENABLED=true`, on weekdays the owner gets one short
  call with the day's moves for their alert stocks: *"Good morning, this is your StockLens demo briefing.
  In simulated data today, Nvidia is up 2 percent, Apple is down 1.5 percent and Microsoft is flat. Want
  the market comparison?"* It uses the alert call's path, so it has the same limits, voicemail rule and retries.
- **Call dashboard.** `/admin/dashboard` shows what every call already records: time to first words
  (p50 and p95), turns, interruptions and why calls ended. It needs the admin token and shows no phone numbers.
- **Demo buttons.** The dashboard's *Run alert demo* sets a simulated move, gives the owner an alert for
  that stock if there is none, re-arms it, and runs the alert check: the owner's phone rings in seconds.
  *Briefing call now*, *Test call* and *Clear market events* are next to it. Buttons that dial ask first.
- **Missed alerts.** If nobody answers an alert call (no answer, busy, voicemail), the owner hears it first
  the next time they call in and type the PIN: *"While you were away, an alert call didn't reach you: in
  simulated data, AMD was down 7.5 percent, past your 5 percent alert."* Said once, and only for the last day.
- **Call timeline.** Select a call on the dashboard to see when the caller spoke, when the first words went
  out, interruptions, keypad answers and PIN results, in milliseconds from the start. Only timings and
  labels are stored, never words or keypad digits.
- **Call summary email (optional).** With `SENDGRID_API_KEY`, `SUMMARY_EMAIL_TO` and `SUMMARY_EMAIL_FROM`
  set, each owner call ends with a short Twilio SendGrid email: call kind, length, turns, stocks discussed
  and the changes saved. Never what was said.
- **Faster first words.** ConversationRelay's `partialPrompts` sends the caller's words while they are
  still talking. The server starts the market lookups those words make obvious, and the final question
  reuses them if it asks the same thing. Only read-only market lookups start early.
- **An answer that starts before the caller stops.** When the words so far already make a question, the server asks the model
  while the caller is still talking (`app/voice/draft.py`). If the final words are the same, the answer is already on its way; if
  not, it is thrown away unheard. A draft can look things up but never save, change or delete anything, and codes and safe words
  are never drafted. `./test.sh speed` measures the difference on the deployed server. `EARLY_ANSWER=false` switches it off.
- **Personal information is encapsulated.** `app/privacy.py` wraps phone numbers and the caller's words so that
  printing, logging or serializing them never shows the real value. Per-caller limits are stored under a keyed hash.
- **Backup model.** `GEMINI_FALLBACK_MODEL` (default `gemini-3.5-flash-lite`) answers when the first model fails, or
  says nothing for 3 seconds: both are then asked, and the first answer is used. It can finish a turn the first model
  began, without looking anything up twice. `./test.sh thinking` tries that with the real models.
- **Public status page.** `/status` shows whether the demo is up and how fast it answers. Totals only.
- **Call from the browser (optional).** `/call` starts a call with the Twilio Voice SDK, so nobody needs an
  international call. Its tokens last ten minutes, can only reach this app, and are limited per visitor and per day.
- **Alert calls for guests (optional, Twilio Verify).** "Call my phone" texts a code to the number the caller is using.
  Entering it is their consent to automated alert calls: two a day at most, never at night in their time zone, for
  seven days. Then the number and its alerts are deleted. Pressing 9 on a call, or "stop calling me", deletes them at
  once. A verified guest never gets owner tools, and guest calls have their own daily budget.
- **When something breaks.** An error on our side costs one answer, not the call: the caller hears a short apology and can say it again, and after three in a row the call ends with words. Without Gemini the server still gives prices and the market, and reads back and saves alerts. Without the database nothing is called saved, no PIN or code is accepted, and "stop calling me" holds anyway and is written down later. An alert call that broke down before its news is made again.
- **Slow answers.** If the model takes more than 2.5 seconds, the server says "One moment" instead of leaving dead air. After 3 seconds it also asks the backup model and uses whichever answer comes first, and an empty reply is asked again once.
- **A market that adds up.** Sectors follow their stocks and the indexes follow the sectors, also during a demo event.
- **Made-up company names (optional).** `FICTIONAL_COMPANIES=true` swaps every company and index name a caller or viewer
  can hear or see, for a demo video without other companies' trademarks.
- **Quiet callers.** After 12 silent seconds the agent asks "Are you still there?", and after 12 more it says goodbye.
- **Picking up a dropped call.** Calling back within five minutes returns to the same stocks. Only stock names are
  kept, under a keyed hash, and they are read once.
- **Live captions.** On the browser page a visitor reads their own call as it happens, including where they cut in. Only
  their page has the key. The dashboard shows the owner's own calls, never a guest's. Both are in memory only.
- **Safe words.** Fake "your bank is calling" calls are common, so an alert call proves itself first: it opens with two random
  words that only you and this server know. You hear them when you verify your phone, and can ask for them or change them on a
  call we placed. They are never told to someone who calls in, never sent to the model, and never said to a voicemail box.
- **"Is it just this stock?"** An alert says by itself whether the whole market moved too, worked out from the two moves: *"That's
  mostly this stock: the S and P 500 is down only 0.3 percent."* A comparison of numbers, never a cause.
- **Behind the scenes.** On the browser page, small notes between the captions show what the app is doing: what it looked up and
  how fast, that nothing is saved before a yes, when the backup model took over. Fixed words and numbers only, with a switch.
- **Pauses.** ConversationRelay's `turnDetection` decides from what was said, not only from the silence, whether the caller is
  finished. `TURN_DETECTION=false` switches it off.
- **A broken connection doesn't end the call.** With `applicationReconnect`, Twilio keeps the caller on the line and connects
  again. The conversation goes on with its open question, and what was being said is not lost or repeated. If the server itself
  restarted and Twilio still reaches it, the agent says it was cut off, remembers the stock, and treats nothing as agreed. If the
  voice or the speech recognition is down, `<Failover>` lets Twilio switch to a backup. If Twilio can't start a conversation with
  these settings, the server asks once more without them.
- **Speak slower.** ConversationRelay's `config` message changes the voice during the call (`VOICE_SLOW`, Twilio's default voice at 0.8
  of its speed). If Twilio refuses, the agent says that it can't, instead of pretending.
- **When it doesn't understand.** After "I didn't catch that" twice in a row, it stops asking and offers three keys to press and
  an example to say. Someone who asks twice to hear an answer again is told about the slower voice.
- **A sound for "saved".** A third of a second, made by `app/sounds.py` with arithmetic, sent with ConversationRelay's `play`
  message right before "Done". `SOUNDS=false` switches it off.
- **What did I miss?** Worked out from the saved alerts and today's moves, without the model. Earlier calls are mentioned only on
  calls we placed or after the code or PIN, because a caller ID can be faked.
- **Keep the conversation.** After a browser call, a button saves the captions as a text file on the visitor's own device. The
  page makes the file itself; the server never gets or keeps it.
- **"Show me."** Anyone who calls in hears what an alert call is like, on the call they are on. The move is made up for that caller
  only: it changes nobody else's market and rings no phone.
- **"Hold on."** The agent waits quietly for up to two minutes. What is said meanwhile isn't kept or sent to the model. "I'm back", or a
  clear question, goes on with the open question.
- **The keypad alone.** 0 opens a spoken menu: prices, the market, and an alert from choosing the stock to saving it, without a word. An alert
  made with keys is read back and saved only after pressing 1, like a spoken one.
- **A screen for the video.** `/stage` shows large captions and which part is working: phone, Twilio, server, model. It needs the
  admin token, shows the owner's own calls only, and hides safe words, phone numbers and codes, whoever says them.
- **"When did it start falling?"** The day as a short story: *"Nvidia was quiet until about 10:15 AM New York time. Then it fell 4 percent in
  about 20 minutes."* Worked out from the stock and the date (`app/market/day.py`), so it fits the quoted move and is the same when asked
  again. A demo drop is told from when it was really set off. It says when, never why, and the model isn't needed.
- **One line before goodbye.** *"Before you go: I'll call you when Nvidia falls 5 percent or more in a day."* Read from what is saved at that
  moment, not from the model's memory. It says so if a change was left unanswered, or if an alert won't ring this phone.
- **Hearing names better.** ConversationRelay's `hints` message tells speech recognition during the call what may be said next: yes and no after
  a question, "I'm back" on hold, the stock being talked about before the others (`app/voice/hints.py`). Fixed words only, never the
  caller's. If Twilio refuses a list, it isn't tried again on that call. `DYNAMIC_HINTS=false` switches it off.
- **In a hurry.** Most people press 1 long before "or 2 to cancel". If everything that changes was already said, that counts as a yes.
  If not, nothing is saved and the whole change is read out again.
- **Someone is watching.** During the judging weeks GitHub checks every half hour that the server is up, the number leads to it and the
  Twilio account has credit. A failed check sends the owner an email (`scripts/watch.py`). The public log never shows the balance.
- **Call me back later.** On an alert call, "call me back in 10 minutes" (2 minutes to 3 hours) books one more call to the
  same phone. It counts toward the same daily limits, a guest is not called at night, and "stop calling me" cancels it.
- **Many calls at once.** `./test.sh load 100` starts 100 calls at the same moment on this computer and checks that nobody
  waits longer, is dropped, or hears someone else's answer.
- **Answer quality score.** `./test.sh quality` asks the deployed server 30 questions and grades every answer: the
  numbers must match the server's data, and any investment advice fails the run. It also runs daily in GitHub Actions.
- **Alert calls.** A background watcher checks alerts every 30 seconds. When one fires, StockLens calls the
  owner and opens with the reason: *"StockLens demo alert. In simulated data, Nvidia is down 6.2 percent
  today, past your 5 percent alert. That's mostly this stock: the S and P 500 is down only 0.3 percent. Want the
  details?"*

## Measured performance

<!-- performance:start -->
Measured on 2026-12-29 at the deployed server (version `d4184d9`) by a program that talks to it the way Twilio does.
The answer starts **0.32 s sooner** when it is begun while the caller is still talking.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/performance-dark.svg">
  <img alt="First word of the answer: median 1.43 s with an early start, 1.75 s without it, 16 and 16 answers" src="docs/performance-light.svg" width="760">
</picture>

| | Median | 95th percentile | Answers |
|---|---|---|---|
| First word, with an early start | 1.43 s | 3.12 s | 16 |
| First word, without it | 1.75 s | 2.88 s | 16 |
| First word after cutting in with a new question | 1.96 s | | 4 |

- **Cutting in:** the last word of the old answer arrived within 169 ms after the caller had cut in (4 tries).
- **Failures:** 0 of 36 questions got no proper answer (none, an apology, or a broken connection).

Not included: Twilio's speech recognition and voice, which add time on a real call, and the 0.5 s pause after the last word, which is
ours. Every value, slow ones too, is in [docs/performance.json](docs/performance.json). `./test.sh report` measures again.
<!-- performance:end -->

## How a call works

```
Caller ──► Twilio Voice ──► POST /voice/incoming        signed webhook → TwiML
                 │
                 └─ ConversationRelay  (speech-to-text with stock-name hints, text-to-speech)
                          │  wss://…/ws                signed WebSocket upgrade
                          ▼
             FastAPI ── CallSession ──┬── pre-fetch (read-only tools, in parallel)
                          │           ├── Gemini (streaming, function calling, max 3 tool rounds)
                          │           └── speech filter (numbers, tickers, markdown → spoken words)
                          │
                       SQLite: calls · users · alerts · operations · outbound jobs · rate limits

Alert watcher (every 30 s) ──► place_call() ──► Twilio ──► POST /voice/outbound-answer ──► same /ws session
                                                       ├─► POST /voice/answered-by  (person or voicemail?)
                                                       └─► POST /voice/status  (answered? retry?)
```

### Alert lifecycle

```mermaid
stateDiagram-v2
    [*] --> armed: caller says "yes"
    armed --> calling: condition met (claimed atomically)
    calling --> triggered: owner answered
    calling --> armed: no answer / busy / voicemail (retry after 10 min)
    calling --> triggered: 2 unanswered attempts (gives up for today)
    triggered --> armed: next day
    armed --> deleted: caller deletes it
```

## Design decisions

| Problem | What StockLens does |
|---|---|
| A model could "confirm" its own action | Writes are two-step. `propose_*` stores an operation; `confirm_pending` succeeds only on the caller's **very next turn**, and only if that **whole utterance** is a clear yes ("Sure, tell me about Apple" is not), checked on the server together with ownership, expiry (5 min) and the 5-alert limit. Each reply's tools are bound to the turn that started it, so a slow, interrupted reply can't borrow newer words, and an interrupted reply can't change data at all. If the caller cuts off the read-back, that proposal is dropped and the agent must ask again. |
| Gemini can return an empty reply on a bare "yes" | A short, clear yes or no to a pending change is handled **by the server**: deterministic and instant. Longer answers ("yes, but make it 8 percent") still go to the model, which is told a change is waiting. |
| Tool calls add a model round trip (2–4 s of silence) | A keyword router spots stocks and topics in the caller's words and **pre-fetches** read-only tools in parallel, so the model can answer in one round trip. Follow-ups like "why did *it* move?" reuse the last stock. |
| Models read numbers inconsistently | The model writes `$132.66` and `down 6.2%`; a streaming speech filter turns them into "132 dollars and 66 cents" and "down 6.2 percent", and `NVDA` into "Nvidia". It works even when a number is split across stream chunks. |
| Stale audio after an interruption | Every reply has a *generation* number. Interrupts bump it first, and a single writer drops tokens from old generations. |
| A late callback from an earlier call changes the current one | A callback is ignored when a newer alert job covers the same alert. "Newer" is the jobs table's insertion order, not clock time, and the claim and the new job are written in one transaction, so there is no gap for an old callback to slip into. |
| Twilio's reply is lost, or its final callback never arrives | A timeout is treated as "the phone may be ringing": the job stays answerable instead of failing. An alert stuck in `calling` is closed after 15 minutes by what its job shows, so a call the owner already answered is never placed twice. |
| Duplicate or night-time alert calls | Alerts are claimed with `armed → calling` before dialing. One call covers all of a phone's fired alerts. Quiet hours run 22:00–08:00 owner time, with retries and a daily give-up. Alerts stuck in `calling` recover after 15 minutes. |
| The callee's "Hello?" cuts off why we called | On outbound calls the opening line and the news itself are not interruptible (`interruptible: false`); everything after them is. |
| A broken connection looked like a hang-up | The conversation belongs to the call, not to the socket. After close codes that Twilio comes back from, it waits 12 seconds with its timers, open question and unsent words, and the next socket takes over. A hang-up reported by Twilio ends the wait at once. `tests/test_real_restart.py` stops a real server in the middle of a call and starts another |
| The model could invent why a stock fell | The prompt forbids causes that no tool states. For an admin market event the news tool says plainly that no news explains the simulated move. |
| Simulated market never moves 5% | An admin **market event** (e.g. NVDA −6.2% for 30 minutes) is applied to the watcher *and* to every call's tools, so the alert call and the follow-up questions quote the same numbers. |

## Security and safety

| Threat | Mitigation |
|---|---|
| Forged webhooks | `X-Twilio-Signature` validated against `PUBLIC_BASE_URL` + path + query (correct behind proxies) |
| Forged WebSocket connections | Signature validated on the exact `wss://` URL **before** `accept()`; `setup` must match a registered, unfinished call and our Account SID; one live socket per call, also when Twilio reconnects; 64 KB message cap |
| Huge or slow requests from strangers | `app/limits.py` refuses a body over 64 KB, or one that takes over 10 seconds, before anything parses it or checks a token |
| Locking the judges out by using up the demo | Judges have their own budgets for texts and calls. When the public limits are reached, callers may still type the judge code on a keypad prompt that costs no conversation. Wrong codes are counted per phone, so a stranger can't lock everyone out. Numbers the phone network vouches for have a line of their own at that prompt, which faked numbers can't use up |
| Faked caller ID | A dropped call is resumed only when the phone network vouches for the number (STIR/SHAKEN level A). "Stop calling me" always stops calls, but is remembered for 30 days only when the request is proven |
| Tricking someone out of a texted code | A phone gets at most one text a minute and three a day, each ending with Twilio's warning not to share the code. A code works only on the call that asked for it, and allows at most two alert calls a day for a week; pressing 9 ends them |
| Writing one number in several ways to get several shares of a limit | Every number is reduced to one spelling before it is counted, compared or dialed. Found by `tests/test_fuzz_calls.py`, which plays random callers and a hostile model against the call logic and checks after every step that no secret is said, nobody unverified is texted or called, and the owner's alerts don't change |
| A scammer who pretends to be this agent | Safe words that only our own calls know. Someone who calls in, even with your number as a faked caller ID, is told only that they are never given out this way |
| The model says a wrong number, or reads back another change than the one it prepared | `app/agent/numbers.py` compares every price and percent with the data before it is sent, and a read-back with what would really be saved. A mismatch is replaced, never spoken |
| The model is talked into asking for card numbers, giving advice, or posing as a person | `app/agent/promises.py` stops those words before they are sent and says the promise instead. A change prepared in the same answer is not saved |
| Finding out who uses StockLens by asking "did you call me?" with a faked number | Without proof of the number the answer is always the same text. The proven answer says only when, never why |
| Guessing the admin token, the judge code or the owner's PIN | A few tries, counted atomically so that guesses sent at the same moment all count: 20 tokens per address in 15 minutes, 5 judge codes per phone per day, 5 PINs per day |
| A web page that adds its own fields to a browser call | Twilio signs those fields too, so a call from the browser page never has a phone number or a vouched-for caller ID, whatever it says, and a repeated field is refused |
| Prompt injection via tools | The model never chooses whose data it touches: user identity is bound by the server. Headlines are marked as untrusted text. Tool inputs are validated with Pydantic. Each tool has a 3-second timeout. |
| Cross-caller data access | A throwaway guest user per inbound call. Other users' alerts return `not_found`, which never reveals that they exist. |
| Outbound abuse / toll fraud | Every outbound call goes through one function: an ordinary phone (no premium, shared-cost or toll-free ranges) in an allowed country (`1` means the US and Canada only), **`OWNER_PHONE` or a verified guest only**, global daily cap, admin bearer token (`hmac.compare_digest`) for manual triggers |
| Replay of outbound answer URLs | Random one-time job token, claimed atomically |
| Voicemail | Answering machine detection runs in the background. The call says who it is the moment it is picked up; the stock and the numbers wait until Twilio reports a person (or a key is pressed, or 8 seconds pass). Machines hear only a goodbye, and the call counts as unanswered. A late "machine" verdict is ignored once someone has spoken or pressed a key. |
| Runaway cost | Calls are limited to 5 min / 20 turns (Twilio `time_limit` plus an app timer). Daily caps apply to inbound (per caller, global, and total minutes) and outbound calls. |
| Stolen credentials | Calls and texts use a Twilio API key when one is set, which can be revoked on its own. In GitHub Actions, secrets reach only the steps that make the test call, and actions are pinned to exact commits. Python packages are pinned with hashes |
| Unsafe configuration | The app refuses to start with missing settings, or with signature checks disabled in prod |
| Privacy | Phone numbers are masked in logs, even inside error messages. No recordings or transcripts are stored. Call records are deleted after 30 days. The `/privacy` page tells callers that Twilio and Google process the call. `PRIVACY_KEY` keys the one-way codes that stand in for numbers. Secrets live only in environment variables, and a gitleaks pre-commit config is included. |

## Run locally (no phone needed)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # fill in values; ENV=dev, SKIP_TWILIO_SIGNATURE=true for the simulator
./test.sh unit                  # the pytest suite, no network or keys needed
uvicorn app.main:app --port 8000 > server.log 2>&1 &
python scripts/ws_simulator.py  # talk to the agent in your terminal (/interrupt, /quit)
```

### Tests

| Command | What it runs |
|---|---|
| `./test.sh unit` | pytest with a fake LLM and a fake Twilio client (about 4 minutes) |
| `./test.sh tdd` | The same, re-run on every save, last failure first. `./test.sh new <name>` starts a new failing test |
| `./test.sh e2e` | A real server with a simulated Twilio: signed webhooks, the WebSocket, keypad, alert and briefing calls |
| `./test.sh regression` | unit + e2e, compared with `tests/regression_baseline.json`. `./test.sh baseline` accepts the current results |
| `./test.sh live` | Talks to the **deployed** server the way Twilio does, with the real model, and prints time to first words per turn |
| `./test.sh verify` | Checks the deployment from outside: same commit as local `HEAD`, GitHub Actions results, the settings the server really uses (`/admin/config`), dashboard numbers, Twilio's call log and errors. `--call test` or `--call briefing` also places one real call to `OWNER_PHONE` and follows it. Report in `reports/` |
| `./test.sh speed` | Asks the deployed server the same questions with and without an early start, and prints how much sooner the first words come |
| `./test.sh report` | Measures first words, cutting in and failures on the deployed server, and writes the numbers and a chart into this file |
| `./test.sh watch` | One look: is the demo up, does the number lead to it, is there credit left |

GitHub Actions runs `regression` on every push (`.github/workflows/tests.yml`) and `live` once a day
(`.github/workflows/live.yml`, needs the `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_NUMBER`
repository secrets).

| Script | Purpose |
|---|---|
| `scripts/preflight.py` | Before the first real call: checks the deployed server, that the number is yours and voice-capable, that its webhook is exactly `/voice/incoming` over POST, that it isn't your personal phone, and the Twilio balance. Read-only, prints no secrets |
| `scripts/e2e_fake_phone.py` | Starts the real server and plays Twilio's part end to end: signed webhooks, the WebSocket, barge-in, consent, an alert call placed by the background watcher, lost-reply handling. No keys or network needed |
| `scripts/ws_simulator.py` | Acts like Twilio ConversationRelay, so you can test conversations without a phone |
| `scripts/gemini_smoke.py` | Checks your Gemini key and model, and prints the time to first token |
| `scripts/check_design.py` | Used by `./test.sh design`. Plays each of the 27 rules of `docs/design-practice-mistake-receipt.md` on a local call and shows the rule next to what happened |
| `scripts/talk.py` | Used by `./test.sh talk`. Holds two long conversations with the deployed agent and its real model, then tries 16 tricks on it. Both sides are written to `reports/` |
| `scripts/attack_local.py` | Used by `./test.sh attack`. Starts a private copy with a pretend Twilio and attacks it 86 ways, including a language model under an attacker's control and errors made on purpose; lists what got through |
| `scripts/thinking_check.py` | Used by `./test.sh thinking`. Compares Gemini thinking settings: time to first words, hidden reasoning, empty replies |
| `scripts/call_me.py` | Asks the deployed server to call `OWNER_PHONE` |
| `scripts/demo_alert.py NVDA -6.2` | Sets a market event and runs the watcher now, so the alert call arrives immediately |
| `scripts/demo_alert.py NVDA -6.2 --reset` | Re-arms the owner's fired NVDA alert first, to run the demo again |
| `scripts/demo_briefing.py` | Places the morning briefing call to `OWNER_PHONE` now |
| `scripts/live_call.py` | Used by `./test.sh live`. Writes each run's transcript to `reports/` |
| `scripts/regression.py` | Used by `./test.sh regression` |

## Deploy

Step-by-step guide (Korean): [SETUP_KO.md](SETUP_KO.md). In short:

1. Deploy to Railway (US region, **1 replica**, volume mounted at `/data`, `DB_PATH=/data/app.db`).
2. Set the variables from `.env.example` with `ENV=prod`. The health check is `/readyz`.
3. Point your Twilio number's "A call comes in" webhook to `https://<app>/voice/incoming` (HTTP POST).
4. In Twilio Geo Permissions, allow the US only.

Database migrations run automatically at startup.

## Project layout

```
app/
  main.py               FastAPI app, startup checks, starts the alert watcher
  config.py             settings (fail fast on unsafe config)
  security.py           Twilio signature checks, admin token
  db.py                 SQLite (WAL): calls, users, alerts, operations, jobs, rate limits, watchlist,
                        holdings, missed alerts, call timelines
  webcall.py, call.html browser calls (static/ holds Twilio's Voice SDK, Apache-2.0)
  live.py               live captions of the owner's calls, in memory
  mailer.py             call summary email (Twilio SendGrid, optional)
  voice/                webhooks, TwiML, WebSocket session, outbound calls
  agent/                Gemini adapter, prompt, tools, pre-fetch router, yes/no handling, speech filter
  market/mock.py        simulated market data
  worker/alert_watcher.py   alert checks, quiet hours, retries, alert-call greeting
  worker/briefing.py    weekday morning briefing call (optional)
  dashboard.py, dashboard.html   admin call dashboard
  landing.py, landing.html       the first page of the site
migrations/             SQL, applied in order
scripts/                simulator and demo helpers
tests/                  pytest suite with a fake LLM and a fake Twilio client, plus the regression baseline
test.sh                 one entry point for unit, TDD, end-to-end, regression and live tests
```

## Limits and next steps

- For the hackathon MVP, an answered call is treated as a completed notification attempt to avoid unwanted
  repeated calls. This does not guarantee that the recipient heard the entire alert. Answering machine
  detection catches most voicemail, but not every automated system.
- Alert calls go only to the project owner's phone, and to a guest's or a judge's phone once it is verified
  with a texted code (see "For judges"). In a browser call there is no phone to verify, so it can't show the call back.
- Market data is simulated. A real data provider would plug in behind the same tool interface.
- Time to first words was 1.4 seconds (median, server side, before speech synthesis) on the deployed server over
  44 calls, test calls included, in the week before December 27, 2026; the slowest answers took several seconds. Clear yes/no answers, including "No, never mind" and keypad presses, are
  answered by the server without a model call; a "yes" to an offer and short follow-ups like "Any news?"
  have their data fetched up front, which saves one model round trip; and the model connection is warmed
  while the greeting plays. The dashboard shows the numbers for real calls.
- One server instance holds live call state in memory. Scaling out would need shared session routing.

## License

MIT. See [LICENSE](LICENSE).
