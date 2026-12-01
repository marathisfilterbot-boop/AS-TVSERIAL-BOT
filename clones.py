"""Clone bots: extra bot tokens that run the same plugins inside this process."""
import logging

from pyrogram import Client, enums

import commands
import core
from config import Config

log = logging.getLogger("clones")


def _make(token, bot_id):
    return Client(
        f"clone_{bot_id}",
        api_id=Config.API_ID,
        api_hash=Config.API_HASH,
        bot_token=token,
        in_memory=True,
        workers=4,
        plugins=dict(root="plugins"),
        parse_mode=enums.ParseMode.HTML,
    )


async def start_clone(token):
    """Start a clone. Returns the Client; raises if the token is invalid."""
    bot_id = int(token.split(":")[0])
    if bot_id in core.clients:
        return core.clients[bot_id]
    c = _make(token, bot_id)
    await c.start()
    core.clients[c.me.id] = c
    await commands.set_commands(c, is_main=False)
    return c


async def stop_clone(bot_id):
    c = core.clients.pop(bot_id, None)
    if c and c is not core.state["main"]:
        try:
            await c.stop()
        except Exception:
            pass


async def load_all():
    for d in await core.db.list_clones():
        try:
            await start_clone(d["token"])
            log.info("clone started: @%s", d.get("username"))
        except Exception as e:
            log.error("clone @%s failed: %s", d.get("username"), e)
