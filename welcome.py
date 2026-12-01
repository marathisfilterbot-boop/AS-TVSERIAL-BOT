"""Welcome screen: random 4K wallpaper, time-based greeting (IST), menu buttons and info pages."""
import logging
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from config import Config
from core import db, mention, plans_text
from utils import esc

log = logging.getLogger("welcome")

WALLPAPERS = sorted((Path(__file__).parent / "assets" / "wallpapers").glob("*.jpg"))
IST = timezone(timedelta(hours=5, minutes=30))
_file_ids = {}  # (bot_id, file name) -> Telegram file_id, so each image uploads only once per bot

DEVELOPER = "👨‍💻 𝗗𝗲𝘃𝗲𝗹𝗼𝗽𝗲𝗿:- 𝐴𝑁𝑆𝐻𝑈𝐿"

WELCOME = (
    "🚩 <b>Welcome {name}</b> 🚩\n\n"
    "Hey {name}, <b>{greeting}</b>\n\n"
    "I find <b>TV serial episodes</b> in my file channels.\n"
    "Just send the serial name, for example:\n\n"
    "• <code>Sanai Chaughade S01E01</code>\n\n"
    "Misspelled it? I will suggest the right title.\n\n"
    "{developer}"
)


def greeting(now=None):
    hour = (now or datetime.now(IST)).hour
    if 5 <= hour < 12:
        return "Good Morning 🌅"
    if 12 <= hour < 17:
        return "Good Afternoon ☀️"
    if 17 <= hour < 21:
        return "Good Evening 🌇"
    return "Good Night 🌙"


def welcome_text(user):
    return WELCOME.format(name=mention(user), greeting=greeting(), developer=DEVELOPER)


def main_markup(client):
    rows = [
        [Btn("🔰 Add me to your group 🔰", url=f"https://t.me/{client.me.username}?startgroup=true")],
        [Btn("Help 📢", callback_data="wl#help"), Btn("About 📖", callback_data="wl#about")],
        [Btn("Top Searching ⭐", callback_data="wl#top"), Btn("Upgrade 🎟", callback_data="wl#upgrade")],
    ]
    extra = []
    if Config.UPDATES_CHANNEL:
        extra.append(Btn("📢 Updates", url=Config.UPDATES_CHANNEL))
    if Config.SUPPORT_CHAT:
        extra.append(Btn("💬 Support", url=Config.SUPPORT_CHAT))
    if extra:
        rows.append(extra)
    return Markup(rows)


def back_markup():
    return Markup([[Btn("⬅️ Back", callback_data="wl#home")]])


async def about_text(client):
    return (
        "📖 <b>About</b>\n\n"
        f"🤖 Bot: @{client.me.username}\n"
        "🎬 TV serial episode finder\n"
        "🐍 Python · Pyrofork · MongoDB\n\n"
        f"{DEVELOPER}"
    )


async def top_text():
    rows = await db.top_searches(10)
    lines = "\n".join(f"{i}. <code>{esc(r['_id'])}</code> — {r['n']}" for i, r in enumerate(rows, 1))
    return "⭐ <b>Top Searching</b>\n\n" + (lines or "No searches yet.")


async def upgrade_text(client, user_id):
    if not db.on("premium"):
        return "🎟 <b>Upgrade</b>\n\n💎 Premium plans are currently disabled."
    return await plans_text(client, user_id)


async def send_screen(client, m, text, markup):
    """Reply with a random wallpaper; fall back to plain text if the photo cannot be sent."""
    if WALLPAPERS:
        path = random.choice(WALLPAPERS)
        key = (client.me.id, path.name)
        try:
            sent = await m.reply_photo(_file_ids.get(key, str(path)), caption=text, reply_markup=markup, quote=True)
            if sent and sent.photo:
                _file_ids[key] = sent.photo.file_id
            return
        except Exception as e:
            _file_ids.pop(key, None)
            log.warning("welcome photo failed (%s): %s", path.name, e)
    await m.reply(text, reply_markup=markup, quote=True)
