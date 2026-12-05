"""/start, deep links (file, send-all, verification, referral), help, join requests, group tracking."""
import time

from pyrogram import Client, filters
from pyrogram.errors import MessageNotModified

import core
import welcome
from config import Config
from core import db, deliver, main_bot, mention, not_banned, sessions
from searchlib import page_uids

HELP = (
    "<b>How to use</b>\n"
    "• Send a serial name in our group, or here in PM.\n"
    "• Add season / episode / quality / year / language to the name: <code>s02e10 1080p marathi</code>.\n"
    "• Use the filter buttons under the results to pick Language, Season, Episode, Quality or Year.\n\n"
    "<b>Your commands</b>\n"
    "/plans · /myplan · /refer — premium\n"
    "/clone token — make your own bot\n"
    "/topsearch — top searched serials"
)


async def process_payload(client, m, payload):
    """Handle f_/a_ deep links. Returns True if the payload was a file request."""
    user = m.from_user
    if payload.startswith("f_"):
        await deliver(client, user, [payload[2:]], retry_payload=payload)
        return True
    if payload.startswith("a_"):
        try:
            _, sid, page = payload.split("_")
            sess = sessions.get(sid)
            if not sess:
                await m.reply("⌛ This list expired. Please search again.")
                return True
            await deliver(client, user, page_uids(sess, int(page)), retry_payload=payload)
        except ValueError:
            await m.reply("❌ Invalid link.")
        return True
    return False


async def handle_verify(client, m, payload):
    user = m.from_user
    try:
        _, uid, token = payload.split("_", 2)
        uid = int(uid)
    except ValueError:
        return await m.reply("❌ Invalid verification link.")
    if uid != user.id:
        return await m.reply("❌ This link was created for another user.")
    doc = await db.pop_token(token)
    if not doc or doc["uid"] != uid:
        return await m.reply("❌ This link is expired or already used. Request the file again.")
    if db.on("shortener") and doc.get("short", True) and time.time() - doc["ts"] < Config.VERIFY_MIN_SECONDS:
        return await m.reply("⚠️ Verification failed — the link was opened too quickly. Please try again.")
    await db.set_user(user.id, verify_until=time.time() + Config.VERIFY_HOURS * 3600)
    await m.reply(f"✅ Verified! You can use the bot for the next <b>{Config.VERIFY_HOURS} hours</b>.")
    if doc.get("payload"):
        await process_payload(client, m, doc["payload"])


@Client.on_message(filters.command("start") & filters.private & not_banned)
async def start(client, m):
    user = m.from_user
    new = await db.touch_user(user.id, user.first_name)
    if new:
        await core.log_ch(f"👤 New user: {mention(user)} (<code>{user.id}</code>)")
    payload = m.command[1] if len(m.command) > 1 else ""

    if payload.startswith("ref_"):
        if new and db.on("referral") and db.on("premium"):
            try:
                ref = int(payload[4:])
            except ValueError:
                ref = 0
            count, reward = await db.register_referral(ref, user.id)
            if count:
                msg = f"🎉 {mention(user)} joined with your link! Referrals: <b>{count}</b>"
                if reward:
                    msg += f"\n💎 You earned <b>{reward} days</b> of premium!"
                try:
                    await client.send_message(ref, msg)
                except Exception:
                    pass
        payload = ""
    if payload.startswith("verify_"):
        return await handle_verify(client, m, payload)
    if payload == "plans" and db.on("premium"):
        return await m.reply(await core.plans_text(client, user.id), reply_markup=core.plans_markup(), disable_web_page_preview=True)
    if payload == "myplan" and db.on("premium"):
        return await m.reply(await core.myplan_text(client, user.id))
    if payload == "refer" and db.on("premium") and db.on("referral"):
        return await m.reply(await core.refer_text(client, user.id))
    if payload == "follow":
        return await m.reply(
            "🔔 <b>Alerts are on!</b>\nI can now message you when a serial you follow gets a new episode.\n\n"
            "Follow: <code>/follow serial name</code>\nYour list: /following")
    if payload and await process_payload(client, m, payload):
        return

    await welcome.send_screen(client, m, welcome.welcome_text(user), welcome.main_markup(client))


@Client.on_message(filters.command("start") & filters.group & not_banned)
async def start_group(client, m):
    await m.reply("✅ I'm alive! Send a serial name here to search.", quote=True)


@Client.on_message(filters.command("help") & not_banned)
async def help_cmd(client, m):
    await m.reply(HELP)


@Client.on_message(filters.command("about") & not_banned)
async def about_cmd(client, m):
    await m.reply(await welcome.about_text(client))


@Client.on_message(filters.command("topsearch") & not_banned)
async def top_cmd(client, m):
    await m.reply(await welcome.top_text())


@Client.on_callback_query(filters.regex(r"^wl#(home|help|about|top|upgrade)$") & not_banned)
async def welcome_buttons(client, cb):
    page = cb.data.split("#")[1]
    markup = welcome.back_markup()
    if page == "home":
        text, markup = welcome.welcome_text(cb.from_user), welcome.main_markup(client)
    elif page == "help":
        text = HELP
    elif page == "about":
        text = await welcome.about_text(client)
    elif page == "top":
        text = await welcome.top_text()
    else:
        text = await welcome.upgrade_text(client, cb.from_user.id)
        if db.on("premium"):
            markup = core.plans_markup()
    await cb.answer()
    try:
        if cb.message.photo:
            await cb.message.edit_caption(text, reply_markup=markup)
        else:
            await cb.message.edit_text(text, reply_markup=markup)
    except MessageNotModified:
        pass


@Client.on_message(filters.command("id"))
async def id_cmd(client, m):
    text = f"Chat ID: <code>{m.chat.id}</code>"
    if m.from_user:
        text += f"\nYour ID: <code>{m.from_user.id}</code>"
    await m.reply(text)


# --------------------------------------------------------------------------- groups & join requests
@Client.on_message(filters.new_chat_members)
async def added_to_group(client, m):
    if not any(u.id == client.me.id for u in m.new_chat_members):
        return
    if m.chat.id in db.banned_chats:
        try:
            await m.reply("🚫 This chat is banned from using the bot.")
            await client.leave_chat(m.chat.id)
        except Exception:
            pass
        return
    if await db.touch_chat(m.chat.id, m.chat.title or "", str(m.chat.type)):
        await core.log_ch(f"➕ Added to <b>{m.chat.title}</b> (<code>{m.chat.id}</code>) via @{client.me.username}")
    await m.reply("Thanks for adding me! 🎬 Send a serial name to search.")


@Client.on_chat_member_updated(main_bot)
async def member_changed(client, upd):
    """Someone joined or left a force-sub channel: forget what we knew, so leaving takes effect at once."""
    new = upd.new_chat_member
    if not new or not getattr(new, "user", None) or upd.chat.id not in await db.fsub_chats():
        return
    uid, cid = new.user.id, upd.chat.id
    core._joined.pop((uid, cid), None)
    core._cleaned.pop((uid, cid), None)
    await db.del_join_request(uid, cid)  # an approved/old join request must not let a user who left back in


@Client.on_chat_join_request(main_bot)
async def join_request(client, req):
    if req.chat.id not in await db.fsub_chats():
        return
    await db.add_join_request(req.from_user.id, req.chat.id)
    if db.on("auto_approve"):
        try:
            await client.approve_chat_join_request(req.chat.id, req.from_user.id)
        except Exception:
            pass
