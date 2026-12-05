"""/settings — admin menu to switch every big feature on or off."""
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from config import Config, FEATURES
from core import admin_only, db, main_bot

LABELS = {k: label for k, label, _d in FEATURES}


async def _requirement(key):
    """Return a message if the feature cannot be enabled yet, else None."""
    if key == "stream" and not (Config.URL and Config.BIN_CHANNEL):
        return "Set URL and BIN_CHANNEL first."
    if key == "shortener" and not Config.SHORTENER_LIST:
        return "Set SHORTENERS (domain|api,domain|api) or SHORTENER_URL + SHORTENER_API first."
    if key == "force_sub" and not await db.fsub_chats():
        return "Add a channel with /addfsub first."
    if key == "multi_db" and len(Config.DATABASE_URIS) < 2:
        return "Set DATABASE_URI2 (a second MongoDB) first."
    if key == "referral" and not db.on("premium"):
        return "Turn on Premium plans first."
    if key == "auto_approve" and not db.on("join_request"):
        return "Turn on Request-to-join first."
    return None


def _panel():
    rows, pair = [], []
    for key, label, _d in FEATURES:
        pair.append(Btn(f"{'✅' if db.on(key) else '❌'} {label}", callback_data=f"set#{key}"))
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    rows.append([Btn("🔄 Refresh", callback_data="set#_refresh"), Btn("✖️ Close", callback_data="close")])
    text = "⚙️ <b>Bot settings</b>\nTap a feature to switch it on ✅ or off ❌. Changes apply instantly and are saved."
    return text, Markup(rows)


@Client.on_message(filters.command("settings") & admin_only & main_bot)
async def settings(client, m):
    text, markup = _panel()
    await m.reply(text, reply_markup=markup)


@Client.on_callback_query(filters.regex(r"^set#") & admin_only & main_bot)
async def toggle(client, cb):
    key = cb.data.split("#", 1)[1]
    if key in LABELS:
        new = not db.on(key)
        if new:
            problem = await _requirement(key)
            if problem:
                return await cb.answer(f"⚠️ {problem}", show_alert=True)
        await db.set_feature(key, new)
        if not new:  # keep dependent switches consistent
            if key == "premium":
                await db.set_feature("referral", False)
            if key == "join_request":
                await db.set_feature("auto_approve", False)
        await cb.answer(f"{LABELS[key]}: {'ON' if new else 'OFF'}")
    else:
        await cb.answer()
    text, markup = _panel()
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^set#") & ~admin_only)
async def not_admin(client, cb):
    await cb.answer("Only bot admins can change settings.", show_alert=True)
