"""Entry point:  python bot.py"""
import asyncio
import json
import logging
import logging.handlers
import os
import sys

from aiohttp import web
from pyrogram import Client, enums, idle
from pyrogram.errors import FloodWait

import clones
import commands
import core
from config import Config
from web import make_app


def setup_logging():
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler("bot.log", maxBytes=5_000_000, backupCount=1, encoding="utf-8")
    sh = logging.StreamHandler()
    for h in (fh, sh):
        h.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=[fh, sh])
    for noisy in ("pyrogram", "aiohttp.access", "pymongo", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


async def main():
    setup_logging()
    log = logging.getLogger("bot")
    miss = Config.missing()
    if miss:
        sys.exit("Missing required settings: " + ", ".join(miss) + "  (see .env.sample)")

    await core.db.connect()
    client = Client(
        "main",
        api_id=Config.API_ID,
        api_hash=Config.API_HASH,
        bot_token=Config.BOT_TOKEN,
        workers=Config.WORKERS,
        in_memory=Config.IN_MEMORY,
        plugins=dict(root="plugins"),
        parse_mode=enums.ParseMode.HTML,
    )
    # open the web port first, so Render/Koyeb health checks pass while we wait out a Telegram FloodWait
    runner = web.AppRunner(make_app())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", Config.PORT).start()

    while True:
        try:
            await client.start()
            break
        except FloodWait as e:
            wait = int(e.value) + 5
            log.warning("Telegram FloodWait at login: sleeping %ss, then retrying", wait)
            try:
                await client.disconnect()
            except Exception:
                pass
            await asyncio.sleep(wait)
    core.state["main"] = client
    core.clients[client.me.id] = client
    log.info("started @%s", client.me.username)
    await commands.set_commands(client)

    await clones.load_all()
    tasks = [asyncio.create_task(core.delete_loop()), asyncio.create_task(core.title_loop())]

    if os.path.exists("restart.json"):
        try:
            info = json.load(open("restart.json"))
            await client.edit_message_text(info["chat"], info["id"], "✅ Restarted successfully.")
        except Exception:
            pass
        os.remove("restart.json")
    await core.log_ch(f"🤖 <b>@{client.me.username}</b> started.")

    await idle()

    for t in tasks:
        t.cancel()
    for c in list(core.clients.values()):
        try:
            await c.stop()
        except Exception:
            pass
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
