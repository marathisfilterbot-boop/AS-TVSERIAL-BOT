"""Stream / download links button shown under delivered files."""
import logging

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from core import db, maybe_short, stream_links

log = logging.getLogger("stream")


@Client.on_callback_query(filters.regex(r"^st#"))
async def stream_cb(client, cb):
    if cb.from_user.id in db.banned_users:
        return await cb.answer("You are banned.", show_alert=True)
    if not db.on("stream"):
        return await cb.answer("Stream / download links are turned off.", show_alert=True)
    await cb.answer("🔗 Creating links…")
    try:
        links = await stream_links(cb.data.split("#", 1)[1])
    except Exception as e:
        log.warning("stream link failed: %s", e)
        links = None
    if not links:
        return await cb.message.reply("❌ Could not create a link for this file.")
    watch, dl = links
    if not db.is_premium(await db.get_user(cb.from_user.id)):
        watch, dl = await maybe_short(watch), await maybe_short(dl)
    await cb.message.reply(
        "🔗 <b>Your links</b>\nOpen the link in a browser or video player (VLC / MX Player).",
        reply_markup=Markup([[Btn("▶️ Watch online", url=watch)], [Btn("⬇️ Fast download", url=dl)]]),
        quote=True,
    )
