# Design: checked numbers, "did you just call me?", and "what can you do?"

Written before the code. Each rule below has at least one test with the same meaning.

## 1. Every number is checked before it is spoken

**Problem.** The prompt tells the model to use only numbers from tools, but a prompt is a request, not a guarantee. A wrong
price is bad. A wrong read-back is worse: "Save an alert at 7 percent?" while 5 is what would be saved makes the caller's
yes worthless.

**Where.** Between the speech cleaner and the socket, on the model's words only. The server's own lines are built from data.

```
model -> SpeechFilter (whole words, "$123.63" -> "123 dollars and 63 cents") -> NumberGuard -> Twilio
                                                                                   ^
                                    Facts: what the tools returned on this call, and today's market
```

**What is a claim.** A money amount or a percent, in digits or in words. Dates, times, counts and phone numbers are not.

**What is it checked against.**

| The sentence | It must match |
|---|---|
| states a fact about a named stock, index or sector ("Nvidia is down 6.2 percent") | that one's own data, with the right direction. Another stock's number doesn't count |
| is about an alert, a level, a "what if", or anything else | any number in this call's tool results, or one the caller said |
| comes with a change that waits for a yes | the number, direction and stock that would really be saved |

Rounding is fine ("about 6 percent" for 6.2).

**What happens to a wrong one.** It is never sent.

- A fact about a stock: the server says the right sentence instead, from the data, and the rest of that answer is dropped,
  because it was built on a wrong number.
- A read-back: the change is said in full by the server. The caller's yes then belongs to the right change.
- No right number exists: "I don't have a checked number for that."

**Speed.** Words go out as they come. Only the words that lead up to a number ("is down ...") wait for that number, which
is the next word or two. The first word of an answer is never held for a check.

**Limits, on purpose.** It checks numbers, not opinions. If the check itself breaks, the answer goes on unchecked and the log
says so: a bug here must not end a call.

## 2. "Did you just call me?"

**Problem.** Someone gets a call from "StockLens" and hangs up, unsure. Safe words help on calls we place. This is the
other direction: they call the number they know and ask.

**What is kept.** One time per call we placed, under the keyed hash that the daily limits already use. No phone number, and
gone after two days.

**Who gets which answer.** Caller ID can be faked, so the true answer is told only where faking is ruled out.

| The call | Answer |
|---|---|
| we placed it | "Yes, I placed this call", and how to check |
| the network vouches for the number (STIR/SHAKEN level A), or the code or PIN was typed | yes, with how long ago, or no |
| anything else | the same words for everybody: "I can't tell you that on this call", and how to check a call |

The third answer never depends on whether we called. Otherwise a stranger with a faked number could learn who uses
StockLens. What a call was about is never said.

## 3. "What can you do?"

**Problem.** A new caller doesn't know what to say, and the model's own list was different every time.

- Three things to say, as exact words that work, chosen by where the caller is: what they haven't tried comes first.
- "What else?" gives the next three.
- After they try one, a short "Next, try: ..." follows, at most twice, and never after an answer that ends in a question.
- An open change is dropped first and that is said, so a "yes" to the guide can't save it.
