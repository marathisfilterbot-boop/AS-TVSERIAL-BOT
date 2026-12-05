"""For everyone: /new (latest additions) and /list (public serial list page)."""
import logging
import time

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from config import Config
from core import ago, db, not_banned
from utils import TTLDict, esc

log = logging.getLogger("browse")
_cache = TTLDict(120, 2)


def _label(season, episode, air):
    if episode is not None:
        return f"S{season:02d}E{episode:02d}" if season else f"E{episode}"
    return str(air) if air else ""


async def latest_text(limit=10):
    """Most recently added serials, newest first (cached for 2 minutes)."""
    cached = _cache.get("latest")
    if cached:
        return cached
    rows = await db.latest_files(500)
    parents = await db.title_parents()
    shown = getattr(db, "_ser_counts", {})
    order, data = [], {}
    for r in rows:
        key = parents.get(r.get("title_key"), r.get("title_key"))
        if not key:
            continue
        if key not in data:
            if len(order) >= limit:
                continue
            order.append(key)
            data[key] = {"ts": r["ts"], "title": (shown.get(key) or (r.get("title"),))[0] or r.get("title") or key, "eps": {}}
        d = data[key]
        ep = (r.get("season") or 0, r.get("episode") if r.get("episode") is not None else -1, r.get("air_date") or "")
        d["eps"][ep] = d["eps"].get(ep, 0) + 1
    if not order:
        return "Nothing has been added yet."
    lines = []
    for i, key in enumerate(order, 1):
        d = data[key]
        season, episode, air = max(d["eps"], key=lambda e: (e[0], e[1], e[2]))
        label = _label(season, None if episode < 0 else episode, air)
        files = d["eps"][(season, episode, air)]
        part = f" — <b>{label}</b> ({files} file{'s' if files != 1 else ''})" if label else ""
        lines.append(f"{i}. <b>{esc(d['title'])}</b>{part} · {ago(d['ts'])}")
    text = "🆕 <b>Latest added</b>\n\n" + "\n".join(lines) + "\n\nType a serial name to get its files. 🔔 Get alerts: /follow"
    _cache["latest"] = text
    return text


async def _answer(client, m, text, markup=None):
    sent = await m.reply(text, quote=True, reply_markup=markup, disable_web_page_preview=True)
    if m.chat.type.name in ("GROUP", "SUPERGROUP") and db.on("auto_delete_group") and Config.GROUP_DELETE_SECONDS > 0:
        await db.schedule_delete(client.me.id, sent.chat.id, sent.id, time.time() + Config.GROUP_DELETE_SECONDS)


@Client.on_message(filters.command(["new", "latest"]) & not_banned)
async def latest_cmd(client, m):
    await _answer(client, m, await latest_text())


@Client.on_message(filters.command(["list", "serials_list"]) & not_banned)
async def list_cmd(client, m):
    if not Config.URL.startswith("http"):
        return await _answer(client, m, "The serial list page is not available right now.")
    markup = Markup([[Btn("📚 Open serial list", url=f"{Config.URL}/list")]])
    await _answer(client, m, "📚 <b>All serials</b>\nSearch the full list A–Z and see how many files each has.", markup)
