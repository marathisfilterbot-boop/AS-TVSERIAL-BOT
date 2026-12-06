"""Search handlers: groups, private chat, result buttons, filters, spell-check suggestions."""
import logging

from pyrogram import Client, filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

import core
from config import Config
from core import db, deliver, mention, not_banned, sessions, spell, cooling
from searchlib import FACETS, facet_values, page_uids, render, run_search

log = logging.getLogger("search")
NOT_CMD = ~filters.regex(r"^[/!.]")


# --------------------------------------------------------------------------- manual / global filters
async def try_filter(client, m):
    f = await db.find_filter(m.chat.id, m.text or "")
    if not f:
        return False
    text, fid = f.get("text") or "", f.get("file_id")
    try:
        if fid:
            await client.send_cached_media(m.chat.id, fid, caption=text or None, reply_to_message_id=m.id)
        elif text:
            await m.reply(text, quote=True)
        else:
            return False
    except Exception:
        if text:
            await m.reply(text, quote=True)
    return True


# --------------------------------------------------------------------------- message handlers
@Client.on_message(filters.text & filters.group & NOT_CMD & not_banned)
async def group_search(client, m):
    if not m.from_user or m.from_user.is_bot or m.via_bot:
        return
    if m.chat.id in db.banned_chats:
        try:
            await client.leave_chat(m.chat.id)
        except Exception:
            pass
        return
    if await db.touch_chat(m.chat.id, m.chat.title or "", str(m.chat.type)):
        await core.log_ch(f"➕ New group: <b>{m.chat.title}</b> (<code>{m.chat.id}</code>)")
    text = m.text.strip()
    if await try_filter(client, m):
        return
    if not db.on("group_search"):
        return
    low = text.lower()
    if not (2 <= len(text) <= 100) or len(text.split()) > 8 or "http" in low or "t.me" in low:
        return
    if cooling(m.from_user.id):
        return
    await run_search(client, text, m.from_user, m, group=True, who=mention(m.from_user))


PM_OFF_DEFAULT = (
    "🙋 <b>HEY {name} 😍,</b>\n\n"
    "<b>YOU CAN SEARCH FOR TV SERIALS ONLY IN OUR GROUP. YOU ARE NOT ALLOWED TO SEARCH DIRECTLY IN THE BOT. "
    "PLEASE JOIN OUR GROUP BY CLICKING THE {button} BUTTON GIVEN BELOW AND SEARCH YOUR FAVOURITE SERIAL THERE 👇</b>\n\n"
    "<blockquote>आप केवल हमारे ग्रुप पर ही टीवी सीरियल सर्च कर सकते हो।\n\n"
    "आपको डायरेक्ट बॉट पर सर्च करने की परमिशन नहीं है। कृपया नीचे दिए गए {button} बटन पर क्लिक करके "
    "हमारे ग्रुप को जॉइन करें और वहां पर अपना पसंदीदा सीरियल सर्च करें।</blockquote>"
)


def pm_off_text(user):
    """Message shown when someone searches in the bot's private chat while PM search is switched off."""
    text = Config.PM_OFF_TEXT or PM_OFF_DEFAULT
    return text.replace("{name}", mention(user)).replace("{button}", Config.GROUP_BUTTON_TEXT)


@Client.on_message(filters.text & filters.private & NOT_CMD & not_banned)
async def pm_search(client, m):
    user = m.from_user
    if await db.touch_user(user.id, user.first_name):
        await core.log_ch(f"👤 New user: {mention(user)} (<code>{user.id}</code>)")
    if await try_filter(client, m):
        return
    if not db.on("pm_search"):
        link = Config.GROUP_LINK or Config.SUPPORT_CHAT
        rows = [[Btn(Config.GROUP_BUTTON_TEXT, url=link)]] if link.startswith("http") else None
        return await m.reply(pm_off_text(user), reply_markup=Markup(rows) if rows else None, disable_web_page_preview=True)
    if not await core.send_force_sub(client, user.id, ""):
        return
    if cooling(user.id):
        return
    await run_search(client, m.text.strip(), user, m, group=False, who=mention(user))


# --------------------------------------------------------------------------- callbacks


async def _auth(cb, sid):
    s = sessions.get(sid)
    if not s:
        await cb.answer("⌛ This search expired — please search again.", show_alert=True)
        return None
    if cb.from_user.id != s["uid"]:
        await cb.answer("This is not your search. Send your own request 🙂", show_alert=True)
        return None
    return s


async def _edit(cb, text, markup):
    try:
        if cb.message.photo:  # result message with a serial poster
            await cb.message.edit_caption(text, reply_markup=markup)
        else:
            await cb.message.edit_text(text, reply_markup=markup)
    except MessageNotModified:
        pass


@Client.on_callback_query(filters.regex(r"^pg#"))
async def on_page(client, cb):
    _, sid, page = cb.data.split("#")
    s = await _auth(cb, sid)
    if not s:
        return
    s["page"] = int(page)
    await _edit(cb, *render(s, sid, client, s["group"]))
    await cb.answer()


FACET_PAGE = 45  # values per page (15 rows x 3) - Telegram allows max 100 buttons per message


@Client.on_callback_query(filters.regex(r"^fk#"))
async def on_facet(client, cb):
    parts = cb.data.split("#")
    sid, kind = parts[1], parts[2]
    fpage = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    s = await _auth(cb, sid)
    if not s:
        return
    label = dict(FACETS)[kind]
    vals = facet_values(s, kind)
    pages = max(1, -(-len(vals) // FACET_PAGE))
    fpage = min(max(fpage, 0), pages - 1)
    btns = [Btn(v, callback_data=f"fv#{sid}#{kind}#{v}") for v in vals[fpage * FACET_PAGE:(fpage + 1) * FACET_PAGE]]
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    if pages > 1:
        nav = []
        if fpage > 0:
            nav.append(Btn("◀️ Prev", callback_data=f"fk#{sid}#{kind}#{fpage - 1}"))
        nav.append(Btn(f"{fpage + 1}/{pages}", callback_data="noop"))
        if fpage < pages - 1:
            nav.append(Btn("Next ▶️", callback_data=f"fk#{sid}#{kind}#{fpage + 1}"))
        rows.append(nav)
    rows.append([Btn("⬅️ Back", callback_data=f"pg#{sid}#{s['page']}")])
    await _edit(cb, f"{label} — choose one: ({len(vals)} total)", Markup(rows))
    await cb.answer()


@Client.on_callback_query(filters.regex(r"^fv#"))
async def on_facet_value(client, cb):
    _, sid, kind, val = cb.data.split("#", 3)
    s = await _auth(cb, sid)
    if not s:
        return
    s["f"][kind] = val
    s["page"] = 0
    await _edit(cb, *render(s, sid, client, s["group"]))
    await cb.answer()


@Client.on_callback_query(filters.regex(r"^fr#"))
async def on_reset(client, cb):
    sid = cb.data.split("#")[1]
    s = await _auth(cb, sid)
    if not s:
        return
    s["f"], s["page"] = {}, 0
    await _edit(cb, *render(s, sid, client, s["group"]))
    await cb.answer()


@Client.on_callback_query(filters.regex(r"^gf#"))
async def on_get_file(client, cb):
    uid = cb.data.split("#", 1)[1]
    if cb.from_user.id in db.banned_users:
        return await cb.answer("You are banned.", show_alert=True)
    await cb.answer("📤 Sending…")
    await deliver(client, cb.from_user, [uid], retry_payload=f"f_{uid}")


@Client.on_callback_query(filters.regex(r"^sa#"))
async def on_send_all(client, cb):
    _, sid, page = cb.data.split("#")
    s = await _auth(cb, sid)
    if not s:
        return
    await cb.answer("📤 Sending…")
    await deliver(client, cb.from_user, page_uids(s, int(page)), retry_payload="")


@Client.on_callback_query(filters.regex(r"^sp#"))
async def on_spell(client, cb):
    item = spell.get(cb.data.split("#")[1])
    if not item:
        return await cb.answer("⌛ Expired — search again.", show_alert=True)
    owner, title = item
    if cb.from_user.id != owner:
        return await cb.answer("This is not your search.", show_alert=True)
    await cb.answer()
    await run_search(
        client, title, cb.from_user, cb.message,
        group=cb.message.chat.type.name != "PRIVATE", who=mention(cb.from_user), edit=True,
    )


@Client.on_callback_query(filters.regex(r"^close$"))
async def on_close(client, cb):
    try:
        await cb.message.delete()
    except Exception:
        await cb.answer("Cannot delete this message.")


@Client.on_callback_query(filters.regex(r"^noop$"))
async def on_noop(client, cb):
    await cb.answer()
