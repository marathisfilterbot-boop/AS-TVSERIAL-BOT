"""Premium plans, referrals and admin premium management."""
import time

from pyrogram import Client, filters

import core
from config import Config
from core import admin_only, db, main_bot, mention, not_banned, plans_text
from utils import esc


def _until(ts):
    return time.strftime("%d %b %Y, %H:%M UTC", time.gmtime(ts))


@Client.on_message(filters.command("plans") & filters.private & not_banned)
async def plans(client, m):
    if not db.on("premium"):
        return await m.reply("💎 Premium plans are currently disabled.")
    await m.reply(await plans_text(client, m.from_user.id))


@Client.on_message(filters.command("myplan") & filters.private & not_banned)
async def myplan(client, m):
    if not db.on("premium"):
        return await m.reply("💎 Premium plans are currently disabled.")
    u = await db.get_user(m.from_user.id)
    if db.is_premium(u):
        return await m.reply(f"💎 <b>Premium active</b> until {_until(u['premium_until'])}")
    text = "You are on the free plan."
    if Config.FREE_DAILY_LIMIT > 0:
        text += f"\nToday: {db.daily_count(u)}/{Config.FREE_DAILY_LIMIT} files."
    await m.reply(text + "\n\n" + await plans_text(client, m.from_user.id))


@Client.on_message(filters.command("refer") & filters.private & not_banned)
async def refer(client, m):
    if not (db.on("premium") and db.on("referral")):
        return await m.reply("🎁 Referral rewards are currently disabled.")
    u = await db.get_user(m.from_user.id)
    n = u.get("refs", 0)
    await m.reply(
        f"🎁 <b>Referral program</b>\nInvite {Config.REFERRAL_TARGET} new users and get {Config.REFERRAL_REWARD_DAYS} days of premium "
        f"(repeats every {Config.REFERRAL_TARGET} invites).\n\nYour referrals: <b>{n}</b>\n"
        f"Your link:\nhttps://t.me/{client.me.username}?start=ref_{m.from_user.id}"
    )


# --------------------------------------------------------------------------- admin
@Client.on_message(filters.command("addpremium") & admin_only & main_bot)
async def add_premium(client, m):
    if len(m.command) < 3 or not m.command[1].isdigit() or not m.command[2].isdigit():
        return await m.reply("Usage: <code>/addpremium user_id days</code>")
    uid, days = int(m.command[1]), int(m.command[2])
    until = await db.add_premium(uid, days)
    await m.reply(f"✅ <code>{uid}</code> is premium until {_until(until)}")
    await core.log_ch(f"💎 Premium +{days}d for <code>{uid}</code> by {mention(m.from_user)}")
    try:
        await client.send_message(uid, f"💎 You are now <b>premium</b> until {_until(until)}. Enjoy!")
    except Exception:
        pass


@Client.on_message(filters.command("rmpremium") & admin_only & main_bot)
async def rm_premium(client, m):
    if len(m.command) < 2 or not m.command[1].isdigit():
        return await m.reply("Usage: <code>/rmpremium user_id</code>")
    await db.remove_premium(int(m.command[1]))
    await m.reply("✅ Premium removed.")


@Client.on_message(filters.command("premiumusers") & admin_only & main_bot)
async def premium_users(client, m):
    rows = await db.premium_users()
    if not rows:
        return await m.reply("No active premium users.")
    rows.sort(key=lambda r: r["premium_until"])
    text = "💎 <b>Premium users</b>\n" + "\n".join(
        f"• <code>{r['_id']}</code> {esc(r.get('name', ''))} — {_until(r['premium_until'])}" for r in rows[:100]
    )
    if len(rows) > 100:
        text += f"\n…and {len(rows) - 100} more"
    await m.reply(text)
