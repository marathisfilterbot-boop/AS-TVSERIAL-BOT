"""Manual filters (per chat) and global filters (all chats). Replies are sent when a keyword appears."""
from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus, ChatType

from core import admin_only, db, is_admin, main_bot, not_banned
from database import GLOBAL
from utils import esc


async def _can_manage(client, m):
    if not m.from_user:
        return False
    if is_admin(m.from_user.id):
        return True
    if m.chat.type == ChatType.PRIVATE:
        return False
    try:
        mem = await client.get_chat_member(m.chat.id, m.from_user.id)
        return mem.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)
    except Exception:
        return False


def _payload(m):
    """Build the stored filter data from the replied message or inline text."""
    r = m.reply_to_message
    parts = m.text.split(None, 2)
    text = parts[2] if len(parts) > 2 else ""
    fid = None
    if r:
        text = (r.text.html if r.text else (r.caption.html if r.caption else "")) or text
        for t in ("document", "video", "photo", "audio", "animation", "sticker", "voice"):
            x = getattr(r, t, None)
            if x:
                fid = x.file_id
                break
    return {"text": text, "file_id": fid}


async def _add(client, m, chat_id, label):
    if len(m.command) < 2:
        return await m.reply(f"Usage: reply to a message with <code>/{m.command[0]} keyword</code>, or <code>/{m.command[0]} keyword reply text</code>")
    kw = m.command[1].lower()
    data = _payload(m)
    if not data["text"] and not data["file_id"]:
        return await m.reply("Give me a reply text or reply to a message.")
    await db.add_filter(chat_id, kw, data)
    await m.reply(f"✅ {label} <code>{esc(kw)}</code> saved.")


@Client.on_message(filters.command("filter") & ~filters.channel & not_banned)
async def add_filter(client, m):
    if not await _can_manage(client, m):
        return await m.reply("Only group admins can add filters.")
    await _add(client, m, m.chat.id, "Filter")


@Client.on_message(filters.command("gfilter") & admin_only & main_bot)
async def add_gfilter(client, m):
    await _add(client, m, GLOBAL, "Global filter")


@Client.on_message(filters.command("filters") & ~filters.channel & not_banned)
async def list_filters(client, m):
    kws = await db.list_filters(m.chat.id)
    await m.reply("🧷 <b>Filters in this chat</b>\n" + ("\n".join(f"• <code>{esc(k)}</code>" for k in kws) or "none"))


@Client.on_message(filters.command("gfilters") & admin_only & main_bot)
async def list_gfilters(client, m):
    kws = await db.list_filters(GLOBAL)
    await m.reply("🌍 <b>Global filters</b>\n" + ("\n".join(f"• <code>{esc(k)}</code>" for k in kws) or "none"))


@Client.on_message(filters.command("stop") & ~filters.channel & not_banned)
async def stop_filter(client, m):
    if not await _can_manage(client, m):
        return await m.reply("Only group admins can remove filters.")
    if len(m.command) < 2:
        return await m.reply("Usage: <code>/stop keyword</code>")
    ok = await db.del_filter(m.chat.id, m.command[1].lower())
    await m.reply("✅ Removed." if ok else "No such filter.")


@Client.on_message(filters.command("gstop") & admin_only & main_bot)
async def stop_gfilter(client, m):
    if len(m.command) < 2:
        return await m.reply("Usage: <code>/gstop keyword</code>")
    ok = await db.del_filter(GLOBAL, m.command[1].lower())
    await m.reply("✅ Removed." if ok else "No such global filter.")


@Client.on_message(filters.command("stopall") & ~filters.channel & not_banned)
async def stop_all(client, m):
    if not await _can_manage(client, m):
        return await m.reply("Only group admins can do that.")
    await db.clear_filters(m.chat.id)
    await m.reply("✅ All filters of this chat removed.")
