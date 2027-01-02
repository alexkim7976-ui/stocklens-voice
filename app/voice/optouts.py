"""""Stop calling me" holds from the moment it is said, also while the database can't write it down."""
import asyncio
import logging

from app import db
from app.logutil import brief, log_event
from app.privacy import PhoneNumber

log = logging.getLogger("optouts")
RETRY_S = (1, 5, 15, 60, 300, 900, 3600)
UNWRITTEN: dict[str, asyncio.Task] = {}        # the phone's code -> still being written down. place_call asks here too.


async def stop(phone: PhoneNumber, remember: bool) -> bool:
    """True once it is written down. Otherwise it counts already, and is tried again until it is."""
    key = phone.rate_key("opt")
    try:
        await db.opt_out(phone.e164, key, remember=remember)
        return True
    except Exception as e:  # noqa: BLE001 - whatever is wrong there, a no is a no
        log.warning("opt-out not written yet err=%s", brief(e))
    if key not in UNWRITTEN:
        UNWRITTEN[key] = asyncio.create_task(_keep_trying(phone, key, remember))
    return False


def stopped(phone: PhoneNumber) -> bool:
    return phone.rate_key("opt") in UNWRITTEN


async def _keep_trying(phone: PhoneNumber, key: str, remember: bool) -> None:
    waits = iter(RETRY_S)
    while True:
        await asyncio.sleep(next(waits, RETRY_S[-1]))
        try:
            await db.opt_out(phone.e164, key, remember=remember)
        except Exception as e:  # noqa: BLE001
            log.warning("opt-out not written yet err=%s", brief(e))
            continue
        log_event(log, "opted_out_late")
        UNWRITTEN.pop(key, None)
        return
