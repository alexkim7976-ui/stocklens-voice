"""Safe words: how a person can tell that an alert call is really from StockLens.

AI voices make fake calls easy. So everyone who gets alert calls has two random words, told to them on
the call where they typed the texted code, and the agent says them at the start of every alert call. A
fake caller doesn't know them.

Rules (app/voice/session.py): said only on a call we placed, once a person is recognized, or on the call
where the phone was just verified. Never to a voicemail box, and never to someone who calls in: a caller
ID can be faked, and asking would be the obvious way to learn them. The model never sees them.
"""
import secrets

FIRST = ("amber azure brave bright bronze calm clever copper coral cosmic crimson crystal daring dusty early "
         "gentle golden happy hidden humble icy ivory jolly lucky mellow misty noble olive orange pearl polar "
         "purple quiet rapid royal rustic scarlet silver sunny velvet violet wild windy wooden").split()
SECOND = ("anchor apricot badger bamboo beacon bridge cactus candle canyon castle comet compass dolphin falcon "
          "feather forest garden harbor island jungle kettle lantern lemon lizard maple meadow mirror mountain "
          "orchard otter panda pepper pillow planet puzzle river rocket saddle sailor tiger tulip tunnel turtle "
          "walnut window").split()


def new() -> str:
    return f"{secrets.choice(FIRST)} {secrets.choice(SECOND)}"
