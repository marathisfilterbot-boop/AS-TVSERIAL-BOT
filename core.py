"""Shared state and helpers used by every plugin (delivery, access gate, logging)."""
import asyncio
import io
import logging
import re
import secrets
import time
from types import SimpleNamespace

from pyrogram import filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import FloodWait, UserNotParticipant
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from config import Config
from database import Database
from utils import TTLDict, esc, format_name, humanbytes, protected_link, shorten, sign, titles_cache

log = logging.getLogger("core")

db = Database()
clients = {}  # bot_id -> pyrogram Client (main bot + clones)
state = {"main": None, "started": time.time(), "indexing": False, "cancel_index": False}
sessions = TTLDict(1800, Config.MAX_SESSIONS)  # search sessions
pending = TTLDict(600, 500)  # admin confirmations
spell = TTLDict(1800, 5000)
req_cache = TTLDict(1800, 5000)  # "request this serial" buttons: key -> (user id, searched text)
_invite_links = TTLDict(6 * 3600, 200)
_joined = TTLDict(20, 50000)  # "is a member" answers are re-checked after 20 seconds, so leaving is noticed quickly
_cleaned = TTLDict(3600, 50000)  # members whose old join-request record was already removed
_cooldown = TTLDict(3, 50000)


# --------------------------------------------------------------------------- filters
def is_admin(uid):
    return uid in Config.ADMINS


async def _main(_, client, __):
    return state["main"] is client


async def _admin(_, __, m):
    u = getattr(m, "from_user", None)
    return bool(u and u.id in Config.ADMINS)


async def _not_banned(_, __, m):
    u = getattr(m, "from_user", None)
    return not (u and u.id in db.banned_users)


main_bot = filters.create(_main)
admin_only = filters.create(_admin)
not_banned = filters.create(_not_banned)


def cooling(user_id):
    """True when the user is sending requests too fast."""
    if user_id in _cooldown:
        return True
    _cooldown[user_id] = 1
    return False


# --------------------------------------------------------------------------- logging
async def log_ch(text):
    if not Config.LOG_CHANNEL or not state["main"]:
        return
    try:
        await state["main"].send_message(Config.LOG_CHANNEL, text, disable_web_page_preview=True)
    except Exception as e:
        log.warning("log channel failed: %s", e)


def mention(user):
    return f'<a href="tg://user?id={user.id}">{esc(user.first_name or str(user.id))}</a>'


# --------------------------------------------------------------------------- captions & links
class _Safe(dict):
    def __missing__(self, key):
        return ""


def make_caption(doc, udoc=None):
    tpl = Config.FILE_CAPTION
    langs = doc.get("language") or []
    data = _Safe(
        file_name=esc(format_name(doc.get("file_name", ""))),
        file_size=humanbytes(doc.get("file_size", 0)),
        title=esc(doc.get("title", "")),
        season=doc.get("season") or "",
        episode=doc.get("episode") or "",
        quality=doc.get("quality") or "",
        year=doc.get("year") or "",
        language=", ".join(langs) if isinstance(langs, list) else langs,
        air_date=doc.get("air_date") or "",
    )
    try:
        return tpl.format_map(data)[:1024]
    except Exception:
        return Config.FILE_CAPTION.format_map(data)[:1024]


async def maybe_short(url):
    return await shorten(url) if db.on("shortener") else url


async def stream_links(uid):
    """(watch_url, download_url) or None. File is copied once to BIN_CHANNEL."""
    if not (db.on("stream") and Config.URL and Config.BIN_CHANNEL):
        return None
    doc = await db.get_file(uid)
    if not doc:
        return None
    bin_id = doc.get("bin_id")
    if not bin_id:
        m = await state["main"].copy_message(Config.BIN_CHANNEL, doc["chat_id"], doc["msg_id"])
        bin_id = m.id
        await db.set_bin_id(uid, bin_id)
    h = sign(bin_id)
    return f"{Config.URL}/watch/{bin_id}/{h}", f"{Config.URL}/dl/{bin_id}/{h}"


def file_markup(uid):
    rows = []
    if db.on("stream") and Config.URL and Config.BIN_CHANNEL:
        rows.append([Btn("▶️ Stream / ⬇️ Download link", callback_data=f"st#{uid}")])
    if Config.JOIN_BUTTON_URL.startswith("http"):
        rows.append([Btn(Config.JOIN_BUTTON_TEXT or "📢 Join Channel", url=Config.JOIN_BUTTON_URL)])
    return Markup(rows) if rows else None


# --------------------------------------------------------------------------- gate: force-sub, verify, limits
async def _invite(ch, meta=None):
    """Join link for a force-sub channel: the custom link given to /addfsub, else one the bot creates."""
    meta = meta or {}
    if meta.get("link"):
        return meta["link"]
    link = _invite_links.get(ch)
    if link:
        return link
    main = state["main"]
    if db.on("join_request") or meta.get("request"):
        link = (await main.create_chat_invite_link(ch, creates_join_request=True)).invite_link
    else:
        link = await main.export_chat_invite_link(ch)
    _invite_links[ch] = link
    return link


async def missing_subs(user_id):
    if not db.on("force_sub"):
        return []
    missing = []
    chats, meta = await db.fsub_config()
    for ch in chats:
        if _joined.get((user_id, ch)):
            continue
        try:
            m = await state["main"].get_chat_member(ch, user_id)
            if m.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
                raise UserNotParticipant()
            _joined[(user_id, ch)] = True
            if (user_id, ch) not in _cleaned:  # a real member needs no join-request record: it must not outlive membership
                _cleaned[(user_id, ch)] = True
                await db.del_join_request(user_id, ch)
        except UserNotParticipant:
            # a pending join request counts as joined for request-to-join channels
            if (db.on("join_request") or meta.get(ch, {}).get("request")) and await db.has_join_request(user_id, ch):
                _joined[(user_id, ch)] = True
            else:
                missing.append(ch)
        except Exception as e:  # misconfigured channel must not lock everybody out
            log.warning("force-sub check failed for %s: %s", ch, e)
    return missing


async def send_force_sub(client, user_id, retry_payload):
    missing = await missing_subs(user_id)
    if not missing:
        return True
    rows = []
    _, meta = await db.fsub_config()
    for i, ch in enumerate(missing, 1):
        try:
            rows.append([Btn(f"📢 Join channel {i}", url=await _invite(ch, meta.get(ch)))])
        except Exception as e:
            log.warning("invite link failed for %s: %s", ch, e)
    if retry_payload:
        rows.append([Btn("🔄 Try again", url=f"https://t.me/{client.me.username}?start={retry_payload}")])
    note = "Send a join request" if db.on("join_request") or any(meta.get(c, {}).get("request") for c in missing) else "Join"
    await client.send_message(
        user_id, f"🔒 <b>{note} to the channel(s) below to use this bot</b>, then press <b>Try again</b>.",
        reply_markup=Markup(rows),
    )
    return False


async def send_verify(client, user, payload):
    """One verify button. With several shorteners configured, every shortener gets its OWN single-use token,
    and the extra ones appear as 'try another server' buttons - so if one shortener is down the user still gets in."""
    async def make(shortener):
        token = secrets.token_urlsafe(8)
        await db.save_token(token, user.id, payload, short=bool(shortener))
        raw = f"https://t.me/{client.me.username}?start=verify_{user.id}_{token}"
        if not shortener:
            return raw
        link = await protected_link(raw, shortener[0], shortener[1])
        if not link:
            await db.pop_token(token)  # unused token of a shortener that failed
        return link

    links = []
    if db.on("shortener") and Config.SHORTENER_LIST:
        res = await asyncio.gather(*[make(s) for s in Config.SHORTENER_LIST])
        links = [l for l in res if l]
        if not links:
            log.warning("verify: ALL shorteners failed - sending a direct link (check /testshort)")
    if not links:  # shortener off, or every shortener is down -> direct link (never block the user)
        links = [await make(None)]
    rows = [[Btn("✅ Verify now", url=links[0])]]
    for n, l in enumerate(links[1:], start=2):
        rows.append([Btn(f"🔁 Link not working? Try server {n}", url=l)])
    if Config.VERIFY_TUTORIAL:
        rows.append([Btn("📖 How to verify", url=Config.VERIFY_TUTORIAL)])
    text = f"🔐 <b>Verification required</b>\n\nVerify once and use the bot freely for <b>{Config.VERIFY_HOURS} hours</b>."
    if db.on("premium"):
        text += "\n\n💎 Premium members skip verification: /plans"
    await client.send_message(user.id, text, reply_markup=Markup(rows))


def until_text(ts):
    return time.strftime("%d %b %Y, %H:%M UTC", time.gmtime(ts))


def admin_link():
    return f"https://t.me/{Config.ADMIN_CONTACT}"


def plans_markup():
    """Buttons under the plans list: buy a plan, my plan, referral, support, terms."""
    rows = [
        [Btn(f"{p.get('emoji', '💳')} {p['name']} — {p['price']}" + (" 🔥" if "popular" in p.get("badge", "").lower() else ""),
             callback_data=f"pl#buy#{i}")]
        for i, p in enumerate(Config.PLANS)
    ]
    second = [Btn("👤 My Plan", callback_data="pl#my")]
    if db.on("referral"):
        second.append(Btn("🎁 Refer & Earn", callback_data="pl#ref"))
    rows.append(second)
    rows.append([Btn("💬 Support", url=admin_link()), Btn("📜 Terms", callback_data="pl#terms")])
    return Markup(rows)


def bar(part, whole, size=10):
    """▰▰▰▱▱▱▱▱▱▱ style progress bar."""
    filled = 0 if whole <= 0 else max(0, min(size, round(part / whole * size)))
    return "▰" * filled + "▱" * (size - filled)


def per_file(plan):
    m = re.search(r"\d+(?:\.\d+)?", plan["price"])
    return f"Rs {float(m.group(0)) / plan['total']:.2f}" if m and plan["total"] else ""


def plan_card(p):
    head = f"{p.get('emoji', '💎')} <b>{esc(p['name']).upper()}</b>  ·  <b>{esc(p['price'])}</b>"
    if p.get("badge"):
        head += f"   <i>{esc(p['badge'])}</i>"
    lines = [f"📅 {p['days']} days", f"📥 {p['daily']} files / day", f"📦 {p['total']} files in total"]
    if per_file(p):
        lines.append(f"💸 ≈ {per_file(p)} per file")
    return head + "\n<blockquote>" + "\n".join(lines) + "</blockquote>"


async def plans_text(client, user_id):
    text = (
        "💎 <b>PREMIUM PLANS</b>\n"
        "<i>More files every day, no verification, no waiting.</i>\n\n"
        + "\n".join(plan_card(p) for p in Config.PLANS)
    )
    free = f"🆓 <b>FREE</b>  ·  {Config.FREE_DAILY_LIMIT} files / day  ·  verification needed" if Config.FREE_DAILY_LIMIT > 0 else ""
    if free:
        text += "\n" + free + "\n"
    text += (
        "\n✨ <b>Why premium?</b>\n"
        "✅ Much bigger daily limit\n"
        "✅ No verification links\n"
        "✅ Pay once, no auto-renewal\n\n"
        "🔒 Pay by UPI · plan starts after payment is verified\n"
        "👇 <b>Tap a plan below to buy</b>"
    )
    if db.on("referral"):
        text += (
            f"\n\n🎁 <b>Want it free?</b> Invite {Config.REFERRAL_TARGET} friends and get "
            f"{Config.REFERRAL_REWARD_DAYS} days.\n🔗 https://t.me/{client.me.username}?start=ref_{user_id}"
        )
    return text


async def myplan_text(client, uid):
    u = await db.get_user(uid)
    if db.is_premium(u):
        plan = db.plan_of(u)
        if not plan:
            return f"💎 <b>Premium active</b>\n📅 Valid until {until_text(u['premium_until'])}"
        left = max(u.get("plan_left", plan["total"]), 0)
        used_today = db.daily_count(u)
        days_left = max(int((u["premium_until"] - time.time()) // 86400), 0)
        text = (
            f"{plan.get('emoji', '💎')} <b>{esc(plan['name']).upper()} PLAN</b>  ✅ <b>Active</b>\n\n"
            f"📅 Valid until {until_text(u['premium_until'])}  (<b>{days_left}</b> days left)\n\n"
            f"📥 Today  <b>{used_today}/{plan['daily']}</b>\n{bar(used_today, plan['daily'])}\n\n"
            f"📦 Files left  <b>{left}/{plan['total']}</b>\n{bar(left, plan['total'])}"
        )
        if left == 0:
            text += "\n\n⚠️ Your plan's file quota is used up - only the free daily limit applies now.\n\n" + await plans_text(client, uid)
        return text
    text = "🆓 <b>You are on the free plan</b>"
    if Config.FREE_DAILY_LIMIT > 0:
        used = db.daily_count(u)
        text += f"\n\n📥 Today  <b>{used}/{Config.FREE_DAILY_LIMIT}</b>\n{bar(used, Config.FREE_DAILY_LIMIT)}"
    return text + "\n\n" + await plans_text(client, uid)


async def refer_text(client, uid):
    u = await db.get_user(uid)
    return (
        f"🎁 <b>Referral program</b>\nInvite {Config.REFERRAL_TARGET} new users and get {Config.REFERRAL_REWARD_DAYS} days of premium "
        f"(repeats every {Config.REFERRAL_TARGET} invites).\n\nYour referrals: <b>{u.get('refs', 0)}</b>\n"
        f"Your link:\nhttps://t.me/{client.me.username}?start=ref_{uid}"
    )


async def gate(client, user, retry_payload="", wanted=1):
    """Run every access check. Returns how many files may be sent now (0 = blocked, prompt already sent)."""
    if not await send_force_sub(client, user.id, retry_payload):
        return 0
    if is_admin(user.id):
        return wanted
    udoc = await db.get_user(user.id)
    premium = db.is_premium(udoc) if db.on("premium") else False
    plan = db.plan_of(udoc) if premium else None
    if premium and not plan:
        return wanted  # old-style premium: no limits
    if plan:
        total_left = udoc.get("plan_left", plan["total"])
        day_left = plan["daily"] - db.daily_count(udoc)
        if total_left > 0 and day_left > 0:
            return min(wanted, total_left, day_left)
        if total_left > 0:
            await client.send_message(
                user.id,
                f"⛔ Today's limit of {plan['daily']} files for your <b>{esc(plan['name'])}</b> plan is over. "
                "It resets at midnight (IST).\n\n⬆️ Want more? /plans",
                reply_markup=plans_markup(),
            )
            return 0
        # the plan's whole file quota is used up: from now on only the free daily limit applies (no verification)
        left = Config.FREE_DAILY_LIMIT - db.daily_count(udoc) if Config.FREE_DAILY_LIMIT > 0 else wanted
        if left <= 0:
            await client.send_message(
                user.id,
                f"⛔ The {plan['total']} files of your <b>{esc(plan['name'])}</b> plan are used up. "
                "Renew or upgrade to continue.\n\n" + await plans_text(client, user.id),
                reply_markup=plans_markup(),
            )
            return 0
        return min(wanted, left)
    if db.on("token_verify") and udoc.get("verify_until", 0) < time.time():
        await send_verify(client, user, retry_payload)
        return 0
    if db.on("premium") and Config.FREE_DAILY_LIMIT > 0:
        left = Config.FREE_DAILY_LIMIT - db.daily_count(udoc)
        if left <= 0:
            await client.send_message(
                user.id,
                f"⛔ Daily limit of {Config.FREE_DAILY_LIMIT} files reached.\n\n" + await plans_text(client, user.id),
                reply_markup=plans_markup(),
            )
            return 0
        return min(wanted, left)
    return wanted


# --------------------------------------------------------------------------- delivery
_cover_off = False  # set when the installed pyrogram has no video-cover support


async def _send_with_cover(client, chat_id, doc, caption, markup, cover_fid):
    """Send an already-uploaded file by file_id with the poster as Telegram's video cover (no re-upload)."""
    from pyrogram import raw, utils
    from pyrogram.file_id import FileId

    d, p = FileId.decode(doc["file_id"]), FileId.decode(cover_fid)
    media = raw.types.InputMediaDocument(
        id=raw.types.InputDocument(id=d.media_id, access_hash=d.access_hash, file_reference=d.file_reference),
        video_cover=raw.types.InputPhoto(id=p.media_id, access_hash=p.access_hash, file_reference=p.file_reference),
    )
    r = await client.invoke(raw.functions.messages.SendMedia(
        peer=await client.resolve_peer(chat_id),
        media=media,
        random_id=client.rnd_id(),
        reply_markup=await markup.write(client) if markup else None,
        **await utils.parse_text_entities(client, caption, client.parse_mode, None),
    ))
    for u in getattr(r, "updates", []):
        if isinstance(u, (raw.types.UpdateNewMessage, raw.types.UpdateNewChannelMessage)):
            return SimpleNamespace(id=u.message.id)  # deliver() only needs the id (auto-delete)
    return SimpleNamespace(id=0)


async def send_file(client, chat_id, doc, udoc=None, cover_fid=None):
    global _cover_off
    caption = make_caption(doc, udoc)
    markup = file_markup(doc["_id"])
    if cover_fid and not _cover_off:
        try:
            m = await _send_with_cover(client, chat_id, doc, caption, markup, cover_fid)
            if m and m.id:
                return m
        except TypeError as e:  # pyrogram too old: no video_cover field
            _cover_off = True
            log.warning("video cover is not supported by this pyrogram version (%s) - sending without cover", e)
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
        except Exception as e:
            log.warning("cover send failed for %s: %s - sending without cover", doc.get("_id"), e)
    try:
        return await client.send_cached_media(chat_id, doc["file_id"], caption=caption, reply_markup=markup)
    except FloodWait as e:
        await asyncio.sleep(e.value + 1)
        return await client.send_cached_media(chat_id, doc["file_id"], caption=caption, reply_markup=markup)
    except Exception:
        # file_id belongs to the main bot; clones copy straight from the channel instead
        try:
            return await client.copy_message(chat_id, doc["chat_id"], doc["msg_id"], caption=caption, reply_markup=markup)
        except Exception as e:
            log.warning("could not deliver %s: %s", doc["_id"], e)
            return None


poster_fids = {}  # (bot_id, poster id) -> Telegram file_id (file_ids are bot specific)


async def send_poster(client, chat_id, pid, caption, reply_markup=None, reply_to=None):
    """Send a serial poster. The first send uploads the stored image, later sends reuse Telegram's file_id."""
    key = (client.me.id, pid)
    kw = dict(caption=caption, reply_markup=reply_markup, reply_to_message_id=reply_to)
    fid = poster_fids.get(key)
    if fid:
        try:
            return await client.send_photo(chat_id, fid, **kw)
        except Exception:
            poster_fids.pop(key, None)
    doc = await db.get_poster(pid)
    if not doc:
        return None
    bio = io.BytesIO(bytes(doc["photo"]))
    bio.name = "poster.jpg"
    try:
        msg = await client.send_photo(chat_id, bio, **kw)
    except Exception as e:
        log.warning("poster send failed: %s", e)
        return None
    if msg and getattr(msg, "photo", None):
        poster_fids[key] = msg.photo.file_id
    return msg


async def cover_fid_for(client, pid):
    """Telegram file_id of the poster photo (for use as a video cover). Uploaded once to BIN/LOG channel if needed."""
    key = (client.me.id, pid)
    fid = poster_fids.get(key)
    if fid:
        return fid
    chan = Config.BIN_CHANNEL or Config.LOG_CHANNEL
    doc = await db.get_poster(pid) if chan else None
    if not doc:
        return None
    bio = io.BytesIO(bytes(doc["photo"]))
    bio.name = "poster.jpg"
    try:
        msg = await client.send_photo(chan, bio)
    except Exception as e:
        log.warning("could not upload poster for cover: %s", e)
        return None
    if msg and getattr(msg, "photo", None):
        poster_fids[key] = msg.photo.file_id
        return poster_fids[key]
    return None


async def deliver(client, user, uids, retry_payload=""):
    """Send one or more indexed files to the user's PM, after the access gate."""
    allowed = await gate(client, user, retry_payload, wanted=len(uids))
    if not allowed:
        return 0
    udoc = await db.get_user(user.id)
    docs = []
    for uid in uids[:allowed]:
        doc = await db.get_file(uid)
        if doc:
            docs.append(doc)
        else:
            await client.send_message(user.id, "❌ This file is no longer available.")
    posters = []
    # a separate poster message is skipped while the poster is used as the video cover
    if db.on("poster_file") and not (db.on("video_cover") and not _cover_off):
        seen = set()
        for doc in docs:
            pid = db.poster_for(doc.get("title_key"))
            if pid and pid not in seen and len(seen) < 3:
                seen.add(pid)
                meta = db.poster_meta.get(pid, {})
                cap = meta.get("info") or f"🎬 <b>{esc(meta.get('title', ''))}</b>"
                pm = await send_poster(client, user.id, pid, cap)
                if pm:
                    posters.append(pm)
    sent = []
    covers = {}  # poster id -> cover file_id
    for doc in docs:
        cover = None
        if db.on("video_cover") and not _cover_off:
            pid = db.poster_for(doc.get("title_key"))
            if pid:
                if pid not in covers:
                    covers[pid] = await cover_fid_for(client, pid)
                cover = covers[pid]
        msg = await send_file(client, user.id, doc, udoc, cover)
        if msg:
            sent.append(msg)
        else:
            await client.send_message(user.id, "❌ Could not send this file. Please report it to the admins.")
        await asyncio.sleep(0.3)
    if not sent:
        return 0
    if db.on("premium") and not is_admin(user.id):
        prem = db.is_premium(udoc)
        plan = db.plan_of(udoc) if prem else None
        if not prem or plan:  # free users and limited plans are counted; old-style premium is not
            await db.bump_daily(user.id, len(sent))
        if plan and udoc.get("plan_left", plan["total"]) > 0:
            await db.use_plan(user.id, len(sent))
    if db.on("auto_delete_pm") and Config.AUTO_DELETE_SECONDS > 0:
        when = time.time() + Config.AUTO_DELETE_SECONDS
        note = await client.send_message(
            user.id,
            f"⏳ These files will be deleted in <b>{Config.AUTO_DELETE_SECONDS // 60 or 1} min</b>. "
            "Forward or save them now.",
        )
        for m in posters + sent + [note]:
            await db.schedule_delete(client.me.id, user.id, m.id, when)
    if len(uids) > allowed:
        await client.send_message(user.id, f"ℹ️ Only {allowed} of {len(uids)} files sent (daily limit). /plans")
    return len(sent)


async def reply_temp(client, message, text, seconds=45, **kw):
    """Reply and schedule the reply for deletion (used for 'not found' notices in groups)."""
    m = await message.reply(text, quote=True, **kw)
    await db.schedule_delete(client.me.id, m.chat.id, m.id, time.time() + seconds)
    return m


# --------------------------------------------------------------------------- background loops
async def delete_loop():
    while True:
        try:
            due = await db.due_deletes()
            for d in due:
                c = clients.get(d["bot"])
                if c:
                    try:
                        await c.delete_messages(d["chat"], d["msg"])
                    except Exception:
                        pass
            await db.remove_deletes([d["_id"] for d in due])
        except Exception:
            log.exception("delete loop")
        await asyncio.sleep(20)


async def refresh_titles():
    try:
        titles_cache.set(await db.all_titles())
        log.info("title cache: %d titles", len(titles_cache.keys))
    except Exception:
        log.exception("title cache refresh failed")


async def title_loop():
    while True:
        await refresh_titles()
        await asyncio.sleep(1800)


def ago(ts):
    """'5 min ago' style text."""
    d = max(int(time.time() - ts), 0)
    if d < 90:
        return "just now"
    if d < 3600:
        return f"{d // 60} min ago"
    if d < 86400:
        return f"{d // 3600} h ago"
    return f"{d // 86400} d ago"
