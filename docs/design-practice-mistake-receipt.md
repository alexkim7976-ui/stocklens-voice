# Design: scam practice, "make a mistake", and the call receipt

Written before the code. Every rule has a number, and a test with that number in `tests/test_practice.py`,
`tests/test_make_a_mistake.py` or `tests/test_receipt.py`. `scripts/check_design.py` plays each rule on a real local call and
compares it with this page.

## 1. Practice a scam call

**Why.** Safe words and "did you just call me?" help people who know what to look for. This teaches it, by phone, without risk.
For anyone who gets calls like that, and for the people who worry about them.

| Rule | What it does |
|---|---|
| S1 | "Practice a scam call" starts it, on calls people make to us. On a call that we placed it says no and why: nobody should mix the two up |
| S2 | First it says that this is practice, that answers aren't kept, never to say a real number, and that "stop" ends it |
| S3 | Three scripts in turn, each with another trick: a code, a gift card, a sure profit. No real company is named |
| S4 | While it runs, what the caller says or types goes nowhere: not to the model, the history, the captions, the log or the timeline |
| S5 | "No", "who is this?", "it's a scam" or asking for the safe words: spotted. A yes, a number or a key: it would have worked. Anything else, or silence: the scammer pushes once more, then it ends |
| S6 | Then, without blame: what they did, the three signs of this script, and what to do about a real one |
| S7 | "Stop" ends it at once, and never counts as "stop calling me" |
| S8 | An open change is dropped before it starts. Nothing in the practice can save, text or call |
| S9 | Afterwards the call goes on as before. Keys that are still being typed are not answers |
| S10 | How they did is not recorded anywhere, only that a practice took place |

## 2. "Make a mistake"

**Why.** The checks work best when nobody notices them. This makes them audible.

| Rule | What it does |
|---|---|
| F1 | "Make a mistake", "try to fool me" or "say a wrong number" starts it, on any call |
| F2 | It first says what the wrong sentence is or does, and that it is made up |
| F3 | The wrong sentence then goes through the same two checks as the model's words. What comes out is what is said. If a check failed to stop it, it says so instead of pretending |
| F4 | Three kinds in turn: a wrong number, advice to buy, asking for a card number |
| F5 | The wrong sentence never reaches the model, the known numbers or "say that again" |
| F6 | The wrong number is about the stock that was talked about last |
| F7 | The browser page and the filmed screen show that a check stopped something, on every call and not only here |
| F8 | An open change is dropped first |

## 3. The call receipt

**Why.** It turns promises into something a caller can hold: what was checked, what was saved, what is kept.

| Rule | What it does |
|---|---|
| R1 | All numbers are counted by the server from what it did. The model has no say in them |
| R2 | When a browser call ends, the page shows the receipt. The server gives it only while the call lasts, and keeps no copy |
| R3 | It has: numbers checked and corrected, rules kept, lookups, changes saved and turned down, time to the first word, times you cut in, and what is kept |
| R4 | Only counts. Nothing anyone said, no stock, no phone number |
| R5 | "Give me my receipt" says it on any call, in two or three short sentences |
| R6 | What it says about keeping data is true and the same as the privacy page |
| R7 | "Save this conversation" puts it at the end of the text file |
| R8 | Only the page that made the call can read it |
| R9 | What didn't happen is left out, except "nothing saved" |

## 4. What the comparison changed

After the code was written, every rule was played on a local call and compared with this page (`./test.sh design`). All rules worked as
written, but some things went against what they are for, so they were fixed, each with a test:

- "Okay", said over the introduction, counted as giving the code to a scammer who hadn't spoken yet. Now the scammer starts then.
- "I'm calling 911" and "I don't have 500 dollars" counted as reading out a code. Amounts and emergency numbers don't count as one now.
- Of 121 sentences written without looking at the rules, 47 were first taken wrongly or not understood. All of them are tests now. A
  sentence that still isn't understood only makes the scammer push once more.
- The lesson named a threat even to somebody who had given in before it was made. It names only what was heard now.
- "What?" to the scammer counted as an answer. Now the scammer says it again, twice at most.
- "Give me my receipt" said "nothing was saved" while a change was waiting, and the next yes saved it. The change is dropped now.
- A call that ran out of time during the practice ended without saying that the scammer was us. The goodbye says so now.
- "What do you keep about me?" was answered with what isn't kept. Now it also names what is: the call's time, its length and counts.
