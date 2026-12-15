"""Talk to your local server without a phone.

Run the server with ENV=dev and SKIP_TWILIO_SIGNATURE=true, then:
    python scripts/ws_simulator.py
Type a message and press Enter. Type /interrupt to simulate barge-in, /quit to exit.
"""
import asyncio
import json
import os
import sys
import time
import uuid

import httpx
import websockets

BASE = os.environ.get("SIM_BASE", "http://localhost:8000")


def _account_sid() -> str:
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "")
    if not sid and os.path.exists(".env"):  # fall back to the local .env file
        for line in open(".env"):
            if line.startswith("TWILIO_ACCOUNT_SID="):
                sid = line.split("=", 1)[1].split("#")[0].strip()
    return sid


ACCOUNT = _account_sid()


async def main():
    call_sid = "CAsim" + uuid.uuid4().hex[:27]
    # Register the call the same way Twilio would (signature checks are off in dev).
    async with httpx.AsyncClient() as http:
        r = await http.post(f"{BASE}/voice/incoming",
                            data={"CallSid": call_sid, "AccountSid": ACCOUNT, "From": "+12025550111"})
        if "ConversationRelay" not in r.text:
            sys.exit(f"Server did not return ConversationRelay TwiML: {r.status_code} {r.text[:200]}")

    ws_url = BASE.replace("http", "ws", 1) + "/ws"
    async with websockets.connect(ws_url) as ws:
        await ws.send(json.dumps({"type": "setup", "callSid": call_sid, "accountSid": ACCOUNT,
                                  "customParameters": {"mode": "inbound"}}))
        print("Connected. Type to talk. /interrupt to barge in, /quit to exit.\n")
        loop = asyncio.get_running_loop()
        heard = ""

        async def reader():
            nonlocal heard
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "text":
                    heard += msg["token"]
                    print(msg["token"], end="", flush=True)
                    if msg["last"]:
                        print(f"\n[turn done {time.strftime('%H:%M:%S')}]\n")
                elif msg["type"] == "end":
                    print(f"\n[call ended: {msg.get('handoffData')}]")
                    return

        task = asyncio.create_task(reader())
        while not task.done():
            line = (await loop.run_in_executor(None, sys.stdin.readline)).strip()
            if line == "/quit":
                break
            if line.startswith("/") and line not in ("/interrupt", "/quit"):
                print("Unknown command. Use /interrupt or /quit.")
                continue
            if line == "/interrupt":
                await ws.send(json.dumps({"type": "interrupt",
                                          "utteranceUntilInterrupt": heard[:40],
                                          "durationUntilInterruptMs": 1500}))
                heard = ""
                continue
            if line:
                heard = ""
                await ws.send(json.dumps({"type": "prompt", "voicePrompt": line, "lang": "en-US",
                                          "last": True}))
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
