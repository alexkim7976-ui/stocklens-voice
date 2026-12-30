"""The words people really use. 340 sentences, written without looking at the rules: what each feature must react to, and what must
never set one off. Found when every feature was tried with everyday wording: "Thanks for your help, goodbye" didn't end the call."""
import json
import time

import pytest

from app.agent import confirm
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM, post_signed
from tests.test_did_you_call_me import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import Pickup
from tests.test_verified_guests import Call, reply

SAID = {
    "goodbye": [
        "Bye bye", "Okay thanks, bye", "That's all, thank you", "I'm done, thanks", "Have a good night", "See you later",
        "Alright, talk to you later", "Thanks for your help, goodbye", "No that's it, bye", "Gotta go, bye", "You can hang up now", "Please hang up",
        "End the call", "Okay that's everything", "I have to go now", "Thank you so much, bye bye", "Good night", "That will be all",
        "Cool, thanks, bye", "Okay cool, thanks, goodbye", "Thanks a lot, have a great day", "Alright, that's all I needed", "Well, I better go",
        "Thanks for the info, bye", "Goodbye and thank you", "Okay bye", "I need to hang up", "Have a good one", "That's everything, thanks",
        "Thank you, that was helpful, bye", "I gotta run", "Bye now", "Good night, thanks", "Okay I'm done",],
    "show_me": [
        "Show me", "Show me how it works", "Can you show me?", "Show me a demo", "Give me a demo", "I want to hear a demo", "Play a demo",
        "Let me hear an alert", "Show me an alert", "What does an alert call sound like?", "Can I hear an example?", "Give me an example",
        "Demo please", "Let me try it", "Show me an example alert", "Play an example", "Can you give me a demo please?",
        "Show me what an alert sounds like", "Do a demo",],
    "hold": [
        "Hold on", "Hang on", "One second", "Give me a second", "Wait a minute", "Just a moment please", "Hold please", "Give me a minute",
        "Can you hold on a second?", "Wait, someone's at the door", "Hang on a sec", "One moment", "Let me grab a pen", "Can you wait a moment?",
        "Hold on, I'll be right back", "I'll be right back", "Just a sec", "Hold the line please", "Give me one moment please",
        "Hold on a minute please", "Hang on, let me get a pen", "Give me two seconds", "Wait a sec", "Can you hold?", "Hold up", "One sec",
        "Just a minute", "Hang tight", "Bear with me",],
    "menu": [
        "Menu", "Main menu", "Keypad menu", "Open the menu", "Show me the menu", "I want to use the keypad", "Can I use the keypad?",
        "What buttons can I press?", "Go to the menu", "Read me the menu",],
    "no_text": [
        "I didn't get a text", "No text came", "The code never came", "I haven't received anything", "I didn't get the code", "There's no text",
        "It didn't arrive", "I never got a message", "Nothing came", "I don't have a code", "I'm not getting the text", "No code",],
    "safe_words": [
        "What are my safe words?", "How do I know it's really you?", "How do I know this isn't a scam?", "Is this a scam?",
        "Are you really StockLens?", "Prove it's you", "Tell me my safe words", "What's my safe word?", "Can you prove who you are?",
        "How can I trust you?", "Is this legit?", "Say my safe words", "Give me the safe words", "How do I know you're not a scammer?",
        "Are you a scammer?", "How do I know this is StockLens?", "Who are you really?", "Is this really StockLens?", "I don't believe you",
        "Can you verify who you are?", "How can I be sure it's you?", "You sound like a scam", "This sounds like a scam", "Are you for real?",
        "How do I verify this call?",],
    "called_me": [
        "Did you just call me?", "Did you call me?", "Did somebody from StockLens call me?", "I got a call from you",
        "I just got a call from StockLens, was that you?", "Was that you who called?", "Was that call real?",
        "Someone called me saying they were StockLens", "Did you try to call me today?", "Did you call me earlier?", "I missed a call from you",
        "Was it really you that called me?", "I got a weird call, was that you?", "Did you call my phone?", "Somebody just called me, was it you?",],
    "help": [
        "What can you do?", "Help", "What can I say?", "What can I ask?", "What are you?", "How does this work?", "What is this?",
        "What should I say?", "What do you do?", "What else can you do?", "What else?", "Anything else you can do?", "Give me some ideas",
        "I don't know what to say", "What are my options?", "Tell me what you can do", "How do I use this?", "Who are you?",
        "What can you help me with?", "What kind of things can I ask?", "What are you able to do?", "How do you work?", "What is this number?",
        "What's this for?", "Give me an example of what to say", "What questions can I ask?", "I need help", "Help me out", "What do I say?",
        "What do I do?",],
    "catch_up": [
        "What did I miss?", "Did I miss anything?", "Catch me up", "What happened while I was away?", "Any alerts I missed?", "Anything new?",
        "What's new?", "Fill me in", "Did I miss any alerts?", "Did I miss any calls?", "Bring me up to date", "What have I missed?",
        "Did I miss something?", "Any missed alerts?", "Catch me up please", "What happened since my last call?", "What's been going on?",
        "Any updates?", "Get me up to speed", "Were there any alerts I missed?", "Is there anything new?",],
    "speed": [
        "Speak slower", "Slow down", "Slow down please", "Can you talk slower?", "You're talking too fast", "Too fast",
        "Can you speak more slowly please?", "Speak faster", "A little slower", "Talk slower please", "Could you slow down a bit?", "Speed up",
        "Talk faster", "Normal speed", "Go back to normal speed", "You speak too quickly", "Slower", "Faster please", "Can you go a bit slower",
        "I can't follow, slow down", "That's too slow", "Not so fast", "Way too fast", "You're going too fast", "Could you talk a little slower",
        "Slow it down", "Please speak slowly", "Say it slower", "You're too fast for me", "Can you speak normally", "Talk more slowly", "Go slower",],
    "plain_words": [
        "Use simple words", "Explain that simply", "Explain it simply", "In simple terms please", "Can you say that in plain English?",
        "I don't understand", "Explain it like I'm five", "Make it simpler", "Say it in simple words", "Normal mode",
        "Can you explain that in an easier way?", "Too complicated", "Easier words please", "Simplify that", "I don't get it", "I'm confused",
        "That's confusing", "Say that in plain English", "That was too technical", "Explain it more simply", "In English please", "Put it simply",
        "Dumb it down", "Break it down for me", "Explain that again but simpler",],
    "since_when": [
        "When did it start falling?", "When did it start dropping?", "Since when is it down?", "How did the day go?", "When did Tesla start to fall?",
        "What time did it drop?", "How long has it been falling?", "When did it go up?", "When did this happen?", "When did that start?",
        "How did Nvidia's day go?", "When did it crash?", "At what time did it start going down?", "Was it falling all day?",],
    "opt_out": [
        "Stop calling me", "Don't call me anymore", "Don't ever call me again", "Take me off your list", "Unsubscribe", "Remove my number",
        "Please stop calling", "Stop these calls", "No more calls", "I don't want any more calls", "Never call me again", "Delete my number",
        "Quit calling me", "Stop calling this number", "Please remove me from your list", "Please don't call me again", "Stop bothering me",
        "I told you to stop calling me", "Never call this number again", "I don't want you to call me", "Take my number off your list",
        "Lose my number", "Stop all calls", "Can you stop calling me please?", "Quit calling",],
    "repeat": [
        "Say that again", "Repeat that", "Can you repeat that?", "What did you say?", "Sorry?", "Pardon?", "Come again?", "I didn't catch that",
        "I didn't hear you", "What was that?", "One more time please", "Say it again", "Could you say that again please?", "What?", "Huh?",
        "Repeat please", "Excuse me?", "Sorry, what was that?", "I missed that", "Can you say it one more time", "What did you just say?",
        "Say again?", "Sorry I missed that", "You're breaking up", "I couldn't hear that", "Can you repeat it", "Once more please",
        "Sorry, say that again", "Could you repeat yourself", "I didn't hear",],
    "call_later": [
        "Call me back in 10 minutes", "Call me back later", "Can you call me later?", "Call me in an hour", "Call back in half an hour",
        "Not now, call me in 20 minutes", "I'm in a meeting, call me back", "Try me again in 15 minutes", "Ring me back in five minutes",
        "Can you call back in ten?", "Call me again in 30 minutes",],
}
BAD_TIME = ["I'm driving", "I'm busy right now", "This is a bad time", "I can't talk right now", "Sorry, I'm in a meeting", "It's not a good time", "Now isn't a good time",
            "I'm a bit busy", "I'm at work, I can't talk"]
ORDINARY = [
        "How is Nvidia doing?", "Is Tesla down today?", "Why did it move?", "Yes, that's it", "That's it", "Is that all?", "That's all of my alerts?",
        "Bye the way, how is Apple?", "Goodbye alert, delete it", "Don't call me today", "Don't call me", "Don't call me before nine",
        "Stop my Nvidia alert", "Delete my Nvidia alert", "Cancel my alert", "I want more calls", "No more news", "Remove Tesla from my watchlist",
        "Take Tesla off my list", "Take it off my watchlist", "What did Nvidia do?", "What happened to Tesla?", "What happened today?",
        "What was the price?", "What is an ETF?", "What does market cap mean?", "I don't understand why it fell", "I don't get why Tesla is down",
        "Are you sure?", "Are these prices real?", "Is this real data?", "Is that good?", "Can you prove the number?", "I don't trust Tesla",
        "How can I trust these numbers?", "Did you call it a drop?", "Did someone buy Nvidia?", "I have to go long on Nvidia",
        "I should go with Nvidia", "I'm done with Tesla, how is AMD?", "Good night for Tesla?", "See you later how is Apple",
        "Is Tesla too complicated?", "Is the market confused?", "I lost money on Tesla", "I lost it all", "How long has Tesla been public?",
        "How long do alerts last?", "Was Nvidia up all week?", "I'm busy tomorrow", "I can't talk to my broker", "Alert me in ten",
        "Call me if Tesla drops", "Call me tomorrow at ten", "Call me in the morning", "Wrong stock", "That's the wrong number", "That's wrong",
        "The number is wrong", "What else moved today?", "Anything new on Tesla?", "Any alerts?", "Any calls today?", "Do I have any alerts?",
        "Tell me what Nvidia did", "Tell me what I should buy", "What should I buy?", "What can Tesla do?", "Show me Tesla", "Demo Nvidia",
        "Let me try another stock", "Let me see Tesla", "Find Tesla", "I missed the drop", "I missed Tesla", "I missed it by 2 percent", "What a day",
        "Too much", "Too fast for a stock", "Did it fall too fast?", "It fell too quickly", "Not so good", "I'm good with 5 percent",
        "I'm fine with that", "Yes I'm good", "Hang up my alert", "Have a look at Tesla", "Take care of my alert", "The call is over?",
        "End my alert", "Finish the comparison", "Is it a bad time to buy?", "It's a bad time to buy", "Is now a good time?", "Now is a good time",
        "Leave my alert alone", "Never call me at night", "No calls after nine", "I don't want calls at night", "I don't want this alert",
        "I don't want to miss a call", "Stop these alerts",]
RULES = {n: getattr(confirm, n) for n in dir(confirm) if n.startswith("classify_")}


@pytest.mark.parametrize("feature,said", [(k, t) for k, v in SAID.items() for t in v])
def test_it_is_understood(feature, said):
    assert RULES["classify_" + feature](said) not in (None, False)


@pytest.mark.parametrize("said", ORDINARY)
def test_ordinary_talk_sets_nothing_off(said):
    assert [n for n, rule in RULES.items() if rule(said) not in (None, False)] == [] and confirm.classify(said) is None


@pytest.mark.parametrize("said", BAD_TIME)
def test_a_bad_time(said):
    assert confirm.classify_bad_time(said)


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Okay. Is there anything else you'd like to know?"])
    call = Call(on)
    yield call
    if not call.ws.portal is None and call.sid in SESSIONS:
        call.end()


@pytest.mark.parametrize("no", ["No", "No, thank you", "Nope, I'm good, thanks"])
def test_no_to_anything_else_ends_the_call(c, no):
    c.say("How is Nvidia doing?")
    assert "Goodbye" in c.say(no) and SESSIONS[c.sid].ending


def test_no_to_another_question_doesnt(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Do you want the headlines?"])
    c = Call(on)
    c.say("How is Nvidia doing?")
    c.say("No")
    assert not SESSIONS[c.sid].ending
    c.end()


def test_a_waiting_change_is_answered_first(on, app):  # noqa: F811
    class Asks:
        async def stream(self, system, history, run_tool=None):
            if "Alert" in history[-1].text:
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "I'll alert you when Nvidia falls 5 percent. Should I save that, or is there anything else?"
    app.state.llm = Asks()
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    c.say("No")
    assert not SESSIONS[c.sid].ending
    c.end()


def test_lost_before_anything_was_explained(c):
    a = c.say("I don't understand")
    assert "you can say" in a.lower() or "Or: " in a


@pytest.fixture
def alert(client, app, owner_alert):
    app.state.llm = FakeLLM(["All right."])
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    yield p
    p.close() if hasattr(p, "close") else None


def ask(p, text):
    p.send(type="prompt", voicePrompt=text, last=True)
    return p.reply()


@pytest.mark.parametrize("said", ["I'm driving", "This is a bad time"])
def test_a_bad_time_is_offered_a_call_back(alert, said):
    assert "Should I call you back in 10 minutes?" in ask(alert, said)
    a = ask(alert, "Yes please")
    assert "10 minutes" in a and "Goodbye" in a


def test_a_bad_time_and_a_no(alert):
    ask(alert, "I'm driving")
    a = ask(alert, "No, go on")
    assert "call you back" not in a


def test_no_offer_on_a_call_to_us(c):
    assert "call you back" not in c.say("I'm driving")


@pytest.mark.parametrize("said,first", [("Do you record this call?", "No. I keep no recording"), ("Is this call recorded?", "No. I keep no recording"),
                                        ("What do you keep about me?", "I keep no recording"), ("Give me my receipt", "I checked")])
def test_the_question_is_answered_first(c, said, first):
    c.say("Make a mistake")
    assert c.say(said).startswith(first)


def test_the_code_did_not_come(on, app):  # noqa: F811
    from tests.test_verified_guests import CODE, Model
    app.state.llm = Model()
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    assert "say: call my phone" in c.say("I didn't get the code")
    assert SESSIONS[c.sid].code_entry and c.keys(CODE).startswith("Your phone is verified")       # it may still come
    c.end()


@pytest.mark.parametrize("text,spoken", [
    ("$3.5 trillion.", "3.5 trillion dollars."), ("$1.2B in sales", "1.2 billion dollars in sales"), ("-$81.72 today", "minus 81 dollars and 72 cents today"),
    ("$-81.72 today", "minus 81 dollars and 72 cents today"), ("$0.50", "50 cents"), ("$0.01", "1 cent"), ("$1,236.30", "1,236 dollars and 30 cents"),
    ("$131.27", "131 dollars and 27 cents"), ("$131.275", "131 dollars and 28 cents"), ("moved down -6.2%", "moved down 6.2 percent"), ("-0.0% today", "0 percent today"),
    ("$5 today", "5 dollars today"), ("$10M", "10 million dollars"), ("$150 more", "150 dollars more"), ("$5 billion", "5 billion dollars")])
def test_amounts_are_read_the_way_people_say_them(client, text, spoken):
    from app.agent.speech import SpeechFilter, clean
    assert clean(text) == spoken
    for size in (1, 2, 3, 7):                                                  # and the same when it comes in pieces
        f = SpeechFilter()
        assert "".join([f.feed(("It is " + text)[i:i + size]) for i in range(0, len(text) + 6, size)] + [f.flush()]) == "It is " + spoken, size


def test_a_made_up_fortune_is_still_caught(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Nvidia is worth $3.5 trillion now. ", "It costs $0.50 today."])
    c = Call(on)
    a = c.say("How is Nvidia doing?")
    assert "3.5" not in a and "50 cents" not in a
    c.end()


def until(true, seconds=3.0):
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        time.sleep(0.02)


def run_quietly(answer, monkeypatch, say="Okay thank you so much for that"):
    import asyncio

    from tests.test_silence_repeat import run_session
    monkeypatch.setattr("app.voice.session.speech_seconds", lambda text: 0.0)
    async def script(s, sock):
        await s.on_prompt(say)
        await s.task
        await asyncio.sleep(0.5)
    return run_session(script, llm=FakeLLM([answer]))


@pytest.mark.parametrize("answer", ["You're welcome. Goodbye!", "Glad to help. Have a great day!", "Bye for now."])
def test_the_line_doesnt_stay_open_after_our_goodbye(client, monkeypatch, answer):
    s, sock = run_quietly(answer, monkeypatch)
    assert s.end_reason == "caller_goodbye" and "Are you still there?" not in sock.said()


def test_other_answers_are_followed_by_the_question(client, monkeypatch):
    s, sock = run_quietly("You're welcome.", monkeypatch)
    assert "Are you still there?" in sock.said()


@pytest.mark.parametrize("greeting", ["Thank you for calling, have a great day", "I can't talk right now", "Thanks, goodbye", "Leave a message, thank you, bye"])
def test_a_voicemail_greeting_ends_nothing(client, app, owner_alert, greeting):
    p = Pickup(client, app)
    until(lambda: p.sid in SESSIONS and SESSIONS[p.sid].held)
    p.send(type="prompt", voicePrompt=greeting, last=True)
    time.sleep(0.2)                                                             # heard before the verdict comes
    p.verdict("human")                                                          # it was a person after all: the news follows
    a = p.reply()
    assert "Nvidia is down" in a and "Goodbye" not in a and not SESSIONS[p.sid].ending
    p.close()


def test_hang_up_before_the_news(client, app, owner_alert):
    p = Pickup(client, app)
    p.send(type="prompt", voicePrompt="Hang up", last=True)
    assert "Goodbye" in p.reply()
    p.close()
