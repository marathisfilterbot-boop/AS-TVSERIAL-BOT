"""Follow a serial: /follow <name> -> a private message when a new episode of it is added."""
import asyncio
import logging
from collections import Counter

from pyrogram import Client, filters
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from config import Config
from core import db, not_banned
from utils import esc, parse_query

log = logging.getLogger("follow")
_pending = {}  # (title key, season, episode, air date) -> {"n": files so far, "title": name}


async def resolve_serial(text):
    """Serial name typed by the user -> (title_key, display title) or None."""
    words, _ = parse_query(text)
    if not words:
        return None
    found = await db.search(words, {}, limit=200)
    if not found:
        return None
    parents = await db.title_parents()
    key_of = lambda d: parents.get(d.get("title_key"), d.get("title_key"))
    count = Counter(key_of(d) for d in found if d.get("title_key"))
    if not count:
        return None
    key = count.most_common(1)[0][0]
    title = getattr(db, "_ser_counts", {}).get(key, (None, 0))[0] or next((d["title"] for d in found if key_of(d) == key), key)
    return key, title


def _bot_markup(client, text="🔔 Open bot to get alerts"):
    return Markup([[Btn(text, url=f"https://t.me/{client.me.username}?start=follow")]])


@Client.on_message(filters.command("follow") & not_banned)
async def follow_cmd(client, m):
    if not m.from_user:
        return
    if not db.on("follow"):
        return await m.reply("Alerts are currently switched off.", quote=True)
    text = " ".join(m.command[1:]).strip()
    if not text:
        return await m.reply(
            "Usage: <code>/follow serial name</code>\nYou get a private message when a new episode is added.\n"
            "See your list: /following", quote=True)
    found = await resolve_serial(text)
    if not found:
        return await m.reply(
            f"❌ I could not find <b>{esc(text)}</b>. Check the spelling, or ask for it with /request.", quote=True)
    key, title = found
    await db.touch_user(m.from_user.id, m.from_user.first_name or "")
    res = await db.add_follow(m.from_user.id, key, title)
    if res == "limit":
        return await m.reply(f"⛔ You can follow up to {Config.FOLLOW_LIMIT} serials. Remove one with /unfollow.", quote=True)
    head = "ℹ️ You already follow" if res == "exists" else "🔔 Following"
    note = "\nAlerts come as a private message from this bot."
    in_group = m.chat.type.name in ("GROUP", "SUPERGROUP")
    if in_group:
        note += "\n⚠️ Open the bot once (button below), otherwise Telegram does not let it message you."
    await m.reply(f"{head} <b>{esc(title)}</b>.{note}", quote=True, reply_markup=_bot_markup(client) if in_group else None)


@Client.on_message(filters.command("unfollow") & not_banned)
async def unfollow_cmd(client, m):
    if not m.from_user:
        return
    text = " ".join(m.command[1:]).strip()
    follows = await db.user_follows(m.from_user.id)
    if not text:
        if not follows:
            return await m.reply("You are not following any serial.", quote=True)
        return await m.reply("Usage: <code>/unfollow serial name</code>\n\n" + "\n".join(f"• {esc(f['title'])}" for f in follows), quote=True)
    found = await resolve_serial(text)
    key = found[0] if found else None
    hit = next((f for f in follows if f["key"] == key), None) or next(
        (f for f in follows if text.lower() in f["title"].lower()), None)
    if hit and await db.del_follow(m.from_user.id, hit["key"]):
        return await m.reply(f"🔕 Stopped following <b>{esc(hit['title'])}</b>.", quote=True)
    await m.reply("You are not following that serial. See /following", quote=True)


@Client.on_message(filters.command("following") & not_banned)
async def following_cmd(client, m):
    if not m.from_user:
        return
    follows = await db.user_follows(m.from_user.id)
    if not follows:
        return await m.reply("You are not following any serial yet.\nUse <code>/follow serial name</code>", quote=True)
    await m.reply(
        "🔔 <b>You follow</b>\n" + "\n".join(f"• {esc(f['title'])}" for f in follows) + "\n\nStop: <code>/unfollow name</code>",
        quote=True,
    )


# --------------------------------------------------------------------------- alerts for new episodes
def queue_notify(client, doc):
    """Called for every newly auto-indexed file. Waits a little so all qualities of an episode are uploaded,
    then every follower gets one message."""
    if not db.on("follow") or not doc.get("title_key"):
        return
    if doc.get("episode") is None and not doc.get("air_date"):
        return  # clips and promos are not episodes
    k = (doc["title_key"], doc.get("season"), doc.get("episode"), doc.get("air_date"))
    if k in _pending:
        _pending[k]["n"] += 1
        return
    _pending[k] = {"n": 1, "title": doc.get("title") or doc["title_key"]}
    asyncio.create_task(_send_later(client, k))


def _label(k):
    _, season, episode, air = k
    if episode is not None:
        return f"S{season:02d}E{episode:02d}" if season else f"E{episode}"
    return str(air)


async def _send_later(client, k):
    try:
        await asyncio.sleep(Config.FOLLOW_DELAY_SECONDS)
        info = _pending.pop(k, None) or {"n": 1, "title": k[0]}
        followers = await db.followers_of(k[0])
        if not followers:
            return
        title = followers[0].get("title") or info["title"]
        files = info["n"]
        text = (
            f"🔔 <b>{esc(title)}</b>\n🆕 <b>{_label(k)}</b> is now available ({files} file{'s' if files != 1 else ''}).\n\n"
            "Type the serial name in the group to get it."
        )
        markup = Markup([[Btn("🔎 Open group", url=Config.GROUP_LINK)]]) if Config.GROUP_LINK.startswith("http") else None
        sent = 0
        for uid in dict.fromkeys(f["uid"] for f in followers):
            try:
                await client.send_message(uid, text, reply_markup=markup)
                sent += 1
            except FloodWait as e:
                await asyncio.sleep(e.value + 1)
            except Exception:
                pass  # blocked the bot / never started it
            await asyncio.sleep(0.05)
        log.info("alert %s %s sent to %d/%d followers", title, _label(k), sent, len(followers))
    except Exception:
        log.exception("follow alert failed")
        _pending.pop(k, None)
