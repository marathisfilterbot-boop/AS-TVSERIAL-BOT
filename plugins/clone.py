"""Clone bot creation: users send a BotFather token and get their own bot running the same search."""
import logging
import re

from pyrogram import Client, filters

import clones
import core
from config import Config
from core import admin_only, db, is_admin, main_bot, not_banned
from utils import esc

log = logging.getLogger("clone")
TOKEN = re.compile(r"^\d{6,12}:[\w-]{30,}$")


@Client.on_message(filters.command("clone") & filters.private & main_bot & not_banned)
async def clone(client, m):
    if not db.on("clone"):
        return await m.reply("🧬 Clone bot creation is currently disabled.")
    if len(m.command) < 2 or not TOKEN.match(m.command[1]):
        return await m.reply(
            "🧬 <b>Make your own bot</b>\n1. Open @BotFather → /newbot\n2. Copy the token\n3. Send <code>/clone TOKEN</code> here"
        )
    uid = m.from_user.id
    mine = await db.list_clones(uid)
    if not is_admin(uid) and len(mine) >= Config.MAX_CLONES_PER_USER:
        return await m.reply(f"❌ You can create only {Config.MAX_CLONES_PER_USER} clone bot(s). Use /myclones.")
    token = m.command[1]
    try:
        await m.delete()  # hide the token from the chat
    except Exception:
        pass
    wait = await client.send_message(m.chat.id, "⏳ Starting your bot…")
    try:
        c = await clones.start_clone(token)
    except Exception as e:
        return await wait.edit_text(f"❌ Could not start that bot: <code>{type(e).__name__}</code>\nCheck the token.")
    await db.add_clone(c.me.id, token, c.me.username, uid)
    await wait.edit_text(
        f"✅ Your bot @{c.me.username} is live!\n\n"
        "Add it as admin to your file channels so it can send files, then add it to your groups."
    )
    await core.log_ch(f"🧬 New clone @{c.me.username} by {core.mention(m.from_user)}")


@Client.on_message(filters.command("myclones") & filters.private & main_bot & not_banned)
async def my_clones(client, m):
    rows = await db.list_clones(m.from_user.id)
    if not rows:
        return await m.reply("You have no clone bots. Use /clone.")
    await m.reply("🧬 <b>Your bots</b>\n" + "\n".join(f"• @{esc(r['username'])} (<code>{r['_id']}</code>)" for r in rows))


@Client.on_message(filters.command("delclone") & filters.private & main_bot & not_banned)
async def del_clone(client, m):
    if len(m.command) < 2:
        return await m.reply("Usage: <code>/delclone bot_id</code> (see /myclones)")
    arg = m.command[1].lstrip("@").lower()
    for r in await db.list_clones():
        if str(r["_id"]) == arg or r["username"].lower() == arg:
            if r["owner"] != m.from_user.id and not is_admin(m.from_user.id):
                return await m.reply("❌ That is not your bot.")
            await clones.stop_clone(r["_id"])
            await db.del_clone(r["_id"])
            return await m.reply(f"✅ @{esc(r['username'])} removed.")
    await m.reply("Bot not found.")


@Client.on_message(filters.command("clones") & admin_only & main_bot)
async def all_clones(client, m):
    rows = await db.list_clones()
    await m.reply(
        f"🧬 <b>{len(rows)} clone(s)</b>\n"
        + "\n".join(f"• @{esc(r['username'])} — owner <code>{r['owner']}</code>" for r in rows[:80])
    )
