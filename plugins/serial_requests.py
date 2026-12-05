"""Serial requests: /request <name> -> admins see Added / Not available buttons -> everyone who asked gets a message."""
import logging
from collections import Counter

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

import core
from config import Config
from core import admin_only, db, is_admin, main_bot, mention, not_banned, req_cache
from utils import esc, norm_key, parse_query

log = logging.getLogger("requests")


async def make_request(client, user, text, chat, msg_id):
    """Create a request. Returns plain text for the user."""
    if not db.on("request"):
        return "Requests are currently closed."
    text = " ".join((text or "").split())[:100]
    key = norm_key(text)
    if len(key) < 3:
        return "Please write the serial name, e.g. /request Lakshmi Niwas"
    words, _ = parse_query(text)
    found = await db.search(words, {}, limit=20) if words else []
    if found:
        title = Counter(d.get("title") for d in found if d.get("title")).most_common(1)
        name = title[0][0] if title else text
        return f"✅ {name} is already in our library. Just type its name in the group to get the files."
    if await db.meta.requests.find_one({"key": key, "status": "pending", "uids": user.id}):
        return "ℹ️ You have already requested this serial. We will tell you when it is added."
    if not await db.bump_request(user.id, Config.REQUEST_DAILY_LIMIT):
        return f"⛔ You can send {Config.REQUEST_DAILY_LIMIT} requests per day. Please try again tomorrow."
    rid, state = await db.new_request(user.id, user.first_name or "", chat.id, msg_id, text, key)
    if state == "new":
        await _tell_admins(client, rid, text, user, chat)
    return "✅ Request sent! We will let you know here when it is added."


async def _tell_admins(client, rid, text, user, chat):
    where = f"\n💬 {esc(chat.title)}" if getattr(chat, "title", None) else ""
    info = f"📝 <b>New request</b> <code>{rid}</code>\n🎬 <b>{esc(text)}</b>\n👤 {mention(user)} (<code>{user.id}</code>){where}"
    markup = Markup([[Btn("✅ Added", callback_data=f"rq#ok#{rid}"), Btn("❌ Not available", callback_data=f"rq#no#{rid}")]])
    targets = [Config.REQUEST_CHANNEL] if Config.REQUEST_CHANNEL else list(Config.ADMINS)
    for t in targets:
        try:
            await client.send_message(t, info, reply_markup=markup)
        except Exception as e:
            log.warning("could not send request to %s: %s", t, e)


@Client.on_message(filters.command("request") & not_banned)
async def request_cmd(client, m):
    if not m.from_user:
        return
    text = " ".join(m.command[1:]).strip()
    if not text:
        return await m.reply("Usage: <code>/request serial name</code>\nExample: <code>/request Lakshmi Niwas</code>", quote=True)
    await m.reply(await make_request(client, m.from_user, text, m.chat, m.id), quote=True)


@Client.on_callback_query(filters.regex(r"^rq#"))
async def request_buttons(client, cb):
    parts = cb.data.split("#")
    act = parts[1]
    if act == "q":  # "📝 Request this serial" under a failed search
        data = req_cache.get(parts[2]) if len(parts) > 2 else None
        if not data:
            return await cb.answer("This button expired. Use /request serial name", show_alert=True)
        if cb.from_user.id in db.banned_users:
            return await cb.answer("You are banned.", show_alert=True)
        reply = await make_request(client, cb.from_user, data[1], cb.message.chat, cb.message.id)
        return await cb.answer(reply[:190], show_alert=True)
    # admin decision
    if not is_admin(cb.from_user.id):
        return await cb.answer("Only admins can do this.", show_alert=True)
    ok = act == "ok"
    req = await db.claim_request(parts[2], "done" if ok else "rejected")
    if not req:
        return await cb.answer("This request was already handled.", show_alert=True)
    title = esc(req["title"])
    if ok:
        text = f"✅ <b>{title}</b> has been added! Type its name in the group to get the files."
    else:
        text = f"❌ Sorry, <b>{title}</b> is not available right now. We will add it if we find it."
    markup = None
    if ok and Config.GROUP_LINK.startswith("http"):
        markup = Markup([[Btn("🔎 Open group", url=Config.GROUP_LINK)]])
    sent = 0
    for uid in req["uids"]:
        try:
            await client.send_message(uid, text, reply_markup=markup)
            sent += 1
            continue
        except Exception:
            pass
        chat_id, msg_id = (req.get("where") or {}).get(str(uid), (0, 0))
        if chat_id < 0:  # the user never started the bot: answer in the group instead
            name = esc((req.get("names") or {}).get(str(uid), "") or "there")
            try:
                await client.send_message(
                    chat_id, f'<a href="tg://user?id={uid}">{name}</a>, {text}', reply_to_message_id=msg_id, reply_markup=markup
                )
                sent += 1
            except Exception:
                pass
    await cb.answer(f"Done. {sent}/{len(req['uids'])} people informed.", show_alert=True)
    try:
        await cb.message.edit_text(
            f"{cb.message.text.html}\n\n{'✅ Marked as added' if ok else '❌ Marked as not available'} by {mention(cb.from_user)}",
            reply_markup=None,
        )
    except Exception:
        pass
    await core.log_ch(f"📝 Request <code>{req['_id']}</code> {'added' if ok else 'rejected'}: <b>{title}</b> ({len(req['uids'])} people)")


@Client.on_message(filters.command("requests") & admin_only & main_bot)
async def pending_requests(client, m):
    rows = await db.pending_requests()
    if not rows:
        return await m.reply("No pending requests.")
    lines = [f"• <code>{r['_id']}</code> — <b>{esc(r['title'])}</b> ({len(r['uids'])} people, {core.ago(r['ts'])})" for r in rows]
    await m.reply("📝 <b>Pending requests</b>\n" + "\n".join(lines))
