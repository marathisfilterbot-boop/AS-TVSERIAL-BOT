"""Search sessions, result rendering, facets (language/season/episode/quality/year) and spell check."""
import logging
import re
import secrets
import time
from collections import Counter

from pyrogram.errors import MessageNotModified
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from config import Config

try:  # coloured buttons need a Pyrofork build that has KeyboardButtonStyle
    from pyrogram.types import KeyboardButtonStyle
except Exception:  # older Pyrofork -> plain grey buttons
    KeyboardButtonStyle = None


def CBtn(text, color=None, **kw):
    """Inline button with an optional colour: 'green' | 'blue' | 'red'. Falls back to a plain button."""
    if color and KeyboardButtonStyle is not None and getattr(Config, "COLOR_BUTTONS", True):
        flag = {"green": "bg_success", "blue": "bg_primary", "red": "bg_danger"}[color]
        try:
            return Btn(text, style=KeyboardButtonStyle(**{flag: True}), **kw)
        except Exception:
            pass
    return Btn(text, **kw)
from core import db, reply_temp, req_cache, send_poster, sessions, spell
from utils import display_name, esc, humanbytes, parse_query, titles_cache

FACETS = [
    ("language", "🌐 Language"), ("season", "📺 Season"), ("episode", "🎞 Episode"),
    ("quality", "💿 Quality"), ("year", "📅 Year"),
]

log = logging.getLogger("searchlib")


def sort_key(d):
    # files that have an episode number (or an air date) come first, the rest (clips/promos) go last
    no_ep = 0 if (d.get("episode") is not None or d.get("air_date")) else 1
    return (
        no_ep, (d.get("title") or "").lower(), d.get("season") or 0, d.get("air_date") or "",
        d.get("episode") or 0, (d.get("file_name") or "").lower(),
    )


def btn_label(d):
    """Short button text that always shows the episode: '[222.63 MB] S01E159 · 720p · <rest of name>'.
    The serial name is cut from the file name (it is already in the header), so long serial names
    no longer push the episode number out of the visible part of the button."""
    size = f"[{humanbytes(d.get('file_size'))}] "
    name = display_name(d["file_name"])
    # short serial names fit on the button -> keep the old full file name
    if len(re.sub(r"\s+", " ", d.get("title") or "").strip()) <= Config.LONG_TITLE_LEN:
        return (size + name)[:60]
    ext = re.search(r"\.(mkv|mp4|avi|mov|webm|ts)$", name, re.I)
    if ext:
        name = name[:ext.start()]
    title_words = re.findall(r"\w+", d.get("title") or "")
    if title_words:
        rx = r"^[\W_]*" + r"[\W_]+".join(re.escape(w) for w in title_words) + r"[\W_]*"
        name = re.sub(rx, "", name, count=1, flags=re.I)
    # drop season/episode/quality text from the rest - it is shown in the tag instead
    name = name.replace("_", " ")
    name = re.sub(r"(?i)\bs\d{1,2}[ .-]?e\d{1,4}\b|\b\d{3,4}p\b", " ", name)
    if d.get("air_date"):
        name = re.sub(r"(?i)\b\d{1,2}(st|nd|rd|th)?[ .-]+[a-z]{3,9}[ .-]+\d{4}\b|\b\d{4}-\d{2}-\d{2}\b", " ", name)
    rest = re.sub(r"[\s_]+", " ", name).strip(" -._")
    tag = []
    s, e = d.get("season"), d.get("episode")
    if e is not None:
        tag.append(f"S{s:02d}E{e:02d}" if s is not None else f"E{e:02d}")
    elif d.get("air_date"):
        tag.append(d["air_date"])
    if d.get("quality"):
        tag.append(d["quality"])
    parts = [" ".join(tag)] if tag else []
    if rest:
        parts.append(rest)
    if not parts:  # nothing parsed - fall back to the plain file name
        return (size + display_name(d["file_name"]))[:60]
    return (size + " · ".join(parts))[:60]


def _match(d, kind, val):
    if kind == "language":
        return val in (d.get("language") or [])
    return str(d.get(kind)) == val


def view(sess):
    res = sess["results"]
    for k, v in sess["f"].items():
        res = [d for d in res if _match(d, k, v)]
    return res


def facet_values(sess, kind):
    res = sess["results"]
    for k, v in sess["f"].items():
        if k != kind:
            res = [d for d in res if _match(d, k, v)]
    vals = set()
    for d in res:
        x = d.get(kind)
        if kind == "language":
            vals.update(x or [])
        elif x not in (None, ""):
            vals.add(str(x))
    if kind == "language":
        return sorted(vals, key=str.lower)
    return sorted(vals, key=lambda s: int("".join(c for c in s if c.isdigit()) or 0))


def page_uids(sess, page):
    res = view(sess)
    per = Config.PER_PAGE
    return [d["_id"] for d in res[page * per:(page + 1) * per]]


def render(sess, sid, client, group):
    res = view(sess)
    per = Config.PER_PAGE
    pages = max(1, (len(res) + per - 1) // per)
    page = max(0, min(sess["page"], pages - 1))
    sess["page"] = page
    rows = []
    for d in res[page * per:(page + 1) * per]:
        label = btn_label(d)
        if group:
            rows.append([Btn(label, url=f"https://t.me/{client.me.username}?start=f_{d['_id']}")])
        else:
            rows.append([Btn(label, callback_data=f"gf#{d['_id']}")])
    if res:
        if group:
            rows.append([CBtn("📤 Send all on this page", "green", url=f"https://t.me/{client.me.username}?start=a_{sid}_{page}")])
        else:
            rows.append([CBtn("📤 Send all on this page", "green", callback_data=f"sa#{sid}#{page}")])
    nav = []
    if page > 0:
        nav.append(CBtn("◀️ Back", "blue", callback_data=f"pg#{sid}#{page - 1}"))
    nav.append(Btn(f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(CBtn("Next ▶️", "blue", callback_data=f"pg#{sid}#{page + 1}"))
    rows.append(nav)
    fbtns = [Btn(label, callback_data=f"fk#{sid}#{kind}") for kind, label in FACETS if len(facet_values(sess, kind)) > 1]
    for i in range(0, len(fbtns), 3):
        rows.append(fbtns[i:i + 3])
    if sess["f"]:
        rows.append([Btn("♻️ Reset filters", callback_data=f"fr#{sid}")])
    rows.append([CBtn("✖️ Close", "red", callback_data="close")])
    text = f"🎬 <b>{esc(sess['query'])}</b> — {len(res)} file(s)"
    if sess["f"]:
        text += "\n🔎 " + ", ".join(f"{k}: {v}" for k, v in sess["f"].items())
    if sess.get("note"):
        text += f"\nℹ️ {sess['note']}"
    text += f"\n👤 {sess['who']}"
    if len(sess["results"]) >= Config.MAX_RESULTS:
        text += f"\n⚠️ Showing the first {Config.MAX_RESULTS} matches — add season/episode/year to narrow down."
    if sess.get("info") and len(re.sub(r"<[^>]+>", "", sess["info"])) + len(re.sub(r"<[^>]+>", "", text)) < 950:
        text = sess["info"] + "\n\n" + text
    return text, Markup(rows)


async def _autodel(client, msg, group):
    """Group search results are removed after GROUP_DELETE_SECONDS to keep the group clean."""
    if group and msg and db.on("auto_delete_group") and Config.GROUP_DELETE_SECONDS > 0:
        try:
            await db.schedule_delete(client.me.id, msg.chat.id, msg.id, time.time() + Config.GROUP_DELETE_SECONDS)
        except Exception:
            log.warning("could not schedule result deletion", exc_info=True)


async def _show(client, target, edit, text, markup, pid=None, group=False):
    """Send or edit the result message; with a poster it is a photo message (caption = text)."""
    if pid:
        if edit:
            chat_id = target.chat.id
            try:
                await target.delete()
            except Exception:
                pass
            sent = await send_poster(client, chat_id, pid, text, markup)
            if not sent:
                sent = await client.send_message(chat_id, text, reply_markup=markup)
            await _autodel(client, sent, group)
            return
        sent = await send_poster(client, target.chat.id, pid, text, markup, reply_to=target.id)
        if sent:
            await _autodel(client, sent, group)
            return
    try:
        if edit:
            await target.edit_text(text, reply_markup=markup)
        else:
            await _autodel(client, await target.reply(text, reply_markup=markup, quote=True), group)
    except MessageNotModified:
        pass
    except Exception:
        if not edit:
            raise
        try:  # the old message was a photo: replace it
            await target.delete()
        except Exception:
            pass
        await _autodel(client, await client.send_message(target.chat.id, text, reply_markup=markup), group)


async def run_search(client, query, user, target, *, group, who, edit=False):
    words, flt = parse_query(query)
    if not words and not flt:
        return False
    results = await db.search(words, flt)
    note = ""
    if not results and flt and words:
        results = await db.search(words, {})
        if results:
            note = "No exact match for the season/episode/quality/year you typed — showing everything found."
    if not results:
        if words:
            try:
                await db.record_miss(" ".join(words))
            except Exception:
                log.warning("could not record missed search", exc_info=True)
        await _no_results(client, query, words, user, target, group, edit)
        return False
    if words:  # only searches that found files count for "Top Searching"
        try:
            await db.record_search(" ".join(words))
        except Exception:
            log.warning("could not record search", exc_info=True)
    results.sort(key=sort_key)
    sid = secrets.token_hex(4)
    pid = None
    if db.on("poster"):
        keys = [d.get("title_key") for d in results if d.get("title_key")]
        if keys:
            pid = db.poster_for(Counter(keys).most_common(1)[0][0])
    info = db.poster_meta.get(pid, {}).get("info", "") if pid else ""
    sess = {
        "uid": user.id, "query": query, "results": results, "f": {}, "page": 0, "note": note,
        "who": who, "group": group, "poster": pid, "info": info,
    }
    sessions[sid] = sess
    text, markup = render(sess, sid, client, group)
    await _show(client, target, edit, text, markup, pid, group)
    return True


def _request_row(user, query):
    """'📝 Request this serial' button (the searched text is kept for 30 minutes)."""
    if not db.on("request"):
        return []
    key = secrets.token_hex(4)
    req_cache[key] = (user.id, query)
    return [Btn("📝 Request this serial", callback_data=f"rq#q#{key}")]


async def _no_results(client, query, words, user, target, group, edit):
    sugg = await titles_cache.suggest(" ".join(words) or query, Config.SPELL_LIMIT) if db.on("spell_check") else []
    if sugg:
        rows = []
        for t in sugg:
            key = secrets.token_hex(4)
            spell[key] = (user.id, t)
            rows.append([Btn(f"🔎 {t}"[:60], callback_data=f"sp#{key}")])
        req = _request_row(user, query)
        if req:
            rows.append(req)
        rows.append([Btn("✖️ Close", callback_data="close")])
        text = f"❌ No results for <b>{esc(query)}</b>.\n\n🔤 <b>Did you mean:</b>"
        if edit:
            await target.edit_text(text, reply_markup=Markup(rows))
        else:
            m = await target.reply(text, reply_markup=Markup(rows), quote=True)
            if group:
                await db.schedule_delete(client.me.id, m.chat.id, m.id, time.time() + 120)
        return
    text = f"❌ No results for <b>{esc(query)}</b>.\nCheck the spelling or try just the serial name."
    req = _request_row(user, query)
    markup = Markup([req, [Btn("✖️ Close", callback_data="close")]]) if req else None
    if edit:
        await target.edit_text(text, reply_markup=markup)
    elif group:
        await reply_temp(client, target, text, 90 if markup else 30, reply_markup=markup)
    else:
        await target.reply(text, quote=True, reply_markup=markup)
