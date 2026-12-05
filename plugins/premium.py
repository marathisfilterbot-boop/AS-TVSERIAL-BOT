"""Premium plans, referrals and admin premium management."""
import time

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

import core
from config import Config
from core import admin_only, db, main_bot, mention, not_banned, plans_text
from utils import esc


def _until(ts):
    return time.strftime("%d %b %Y, %H:%M UTC", time.gmtime(ts))


@Client.on_message(filters.command(["plans", "myplan", "refer"]) & filters.group & not_banned)
async def plans_in_group(client, m):
    """Plans are shown in private chat: answer with a button that opens the bot on the right screen."""
    if not db.on("premium"):
        return
    cmd = m.command[0].lower()
    if cmd == "refer" and not db.on("referral"):
        return
    text = {"plans": "💎 <b>Premium plans</b> are shown in the bot's private chat.",
            "myplan": "👤 <b>Your plan</b> is shown in the bot's private chat.",
            "refer": "🎁 <b>Referral</b> details are in the bot's private chat."}[cmd]
    markup = Markup([[Btn("💎 Open in bot", url=f"https://t.me/{client.me.username}?start={cmd}")]])
    await m.reply(text, quote=True, reply_markup=markup)


@Client.on_message(filters.command("plans") & filters.private & not_banned)
async def plans(client, m):
    if not db.on("premium"):
        return await m.reply("💎 Premium plans are currently disabled.")
    await m.reply(await plans_text(client, m.from_user.id), reply_markup=core.plans_markup())


@Client.on_message(filters.command("myplan") & filters.private & not_banned)
async def myplan(client, m):
    if not db.on("premium"):
        return await m.reply("💎 Premium plans are currently disabled.")
    u = await db.get_user(m.from_user.id)
    await m.reply(
        await core.myplan_text(client, m.from_user.id),
        reply_markup=None if db.is_premium(u) else core.plans_markup(),
    )


@Client.on_message(filters.command("refer") & filters.private & not_banned)
async def refer(client, m):
    if not (db.on("premium") and db.on("referral")):
        return await m.reply("🎁 Referral rewards are currently disabled.")
    await m.reply(await core.refer_text(client, m.from_user.id))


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


@Client.on_message(filters.command("addplan") & admin_only & main_bot)
async def add_plan(client, m):
    """/addplan user_id plan_number - plan numbers are the order of /plans (1, 2, 3 ...)."""
    if len(m.command) < 3 or not m.command[1].isdigit() or not m.command[2].isdigit() \
            or not 1 <= int(m.command[2]) <= len(Config.PLANS):
        names = ", ".join(f"{i} = {p['name']}" for i, p in enumerate(Config.PLANS, 1))
        return await m.reply(f"Usage: <code>/addplan user_id plan_number</code>\n{names}")
    uid, plan = int(m.command[1]), Config.PLANS[int(m.command[2]) - 1]
    until, left = await db.grant_plan(uid, plan)
    await m.reply(
        f"✅ <code>{uid}</code> is on <b>{esc(plan['name'])}</b> until {_until(until)}\n"
        f"{plan['daily']} files/day · {left} files left"
    )
    await core.log_ch(f"💎 Plan <b>{esc(plan['name'])}</b> for <code>{uid}</code> by {mention(m.from_user)}")
    try:
        await client.send_message(
            uid,
            f"💎 Your <b>{esc(plan['name'])}</b> plan is active until {_until(until)}.\n"
            f"{plan['daily']} files/day · {left} files in total. Enjoy! /myplan",
        )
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
        f"• <code>{r['_id']}</code> {esc(r.get('name', ''))} — {esc(r.get('plan', 'unlimited'))} — {_until(r['premium_until'])}" for r in rows[:100]
    )
    if len(rows) > 100:
        text += f"\n…and {len(rows) - 100} more"
    await m.reply(text)
