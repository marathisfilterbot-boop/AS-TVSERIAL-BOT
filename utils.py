"""Pure helpers: file-name parser for TV serials, spell check, shortener, small utils."""
import asyncio
import difflib
import hashlib
import hmac
import html
import io
import json
import logging
import re
import time
import unicodedata
from collections import OrderedDict
from datetime import date
from urllib.parse import quote
from urllib.parse import quote_plus

from config import Config

log = logging.getLogger("utils")

esc = html.escape


# --------------------------------------------------------------------------- misc
def humanbytes(size):
    size = float(size or 0)
    labels = ("B", "KB", "MB", "GB", "TB")
    n = 0
    while size >= 1024 and n < len(labels) - 1:
        size /= 1024
        n += 1
    return f"{int(size)} B" if n == 0 else f"{size:.2f} {labels[n]}"


def human_time(seconds):
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d:
        parts.append(f"{d}d")
    if h:
        parts.append(f"{h}h")
    if m:
        parts.append(f"{m}m")
    if s or not parts:
        parts.append(f"{s}s")
    return " ".join(parts)


def sign(value, n=12):
    """Short HMAC used in stream links."""
    return hmac.new(Config.SECRET_KEY.encode(), str(value).encode(), hashlib.sha256).hexdigest()[:n]


class TTLDict:
    """Tiny in-memory cache with expiry and a size cap."""

    def __init__(self, ttl=3600, maxsize=10000):
        self.ttl = ttl
        self.maxsize = maxsize
        self._d = OrderedDict()

    def __setitem__(self, key, value):
        self._d[key] = (time.time() + self.ttl, value)
        self._d.move_to_end(key)
        while len(self._d) > self.maxsize:
            self._d.popitem(last=False)

    def get(self, key, default=None):
        item = self._d.get(key)
        if not item:
            return default
        if item[0] < time.time():
            self._d.pop(key, None)
            return default
        return item[1]

    def __contains__(self, key):
        return self.get(key) is not None

    def pop(self, key, default=None):
        item = self._d.pop(key, None)
        return item[1] if item else default


# --------------------------------------------------------------------------- text normalising
def _keep(ch):
    # keep letters, digits and combining marks (Devanagari vowel signs!)
    return unicodedata.category(ch)[0] in "LNM"


def words(text):
    """Lower-case word list. Works for Latin and Devanagari."""
    text = (text or "").lower()
    return "".join(ch if _keep(ch) else " " for ch in text).split()


# --------------------------------------------------------------------------- TV serial parser
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")

DATE_TXT = re.compile(
    r"(?<![a-z0-9])(\d{1,2})(?:st|nd|rd|th)?[\s._-]*(" + "|".join(_MONTHS) + r")[a-z]*[\s._,'-]*((?:19|20)\d{2})(?![a-z0-9])",
    re.I,
)
DATE_ISO = re.compile(r"(?<![0-9])((?:19|20)\d{2})[-./](\d{1,2})[-./](\d{1,2})(?![0-9])")
DATE_DMY = re.compile(r"(?<![0-9])(\d{1,2})[-./](\d{1,2})[-./]((?:19|20)\d{2})(?![0-9])")
SXE = re.compile(
    r"(?<![a-z0-9])s(?:eason)?[\s._-]*(\d{1,2})[\s._-]*(?:e|ep|episode)[\s._-]*(\d{1,4})(?![a-z0-9])",
    re.I,
)
SEASON = re.compile(r"(?<![a-z0-9])(?:season|s)[\s._-]*(\d{1,2})(?![a-z0-9])", re.I)
EPISODE = re.compile(r"(?<![a-z0-9])(?:episode|ep|e)[\s._-]*(\d{1,4})(?![a-z0-9])", re.I)
XFMT = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{1,3})(?![a-z0-9])", re.I)
RES = re.compile(r"(?<![a-z0-9])(2160p|4k|1440p|1080p|720p|576p|540p|480p|360p|240p)(?![a-z0-9])", re.I)
YEAR = re.compile(r"(?<![a-z0-9])((?:19|20)\d{2})(?![a-z0-9])")
SRC = re.compile(
    r"(?<![a-z0-9])(web[\s._-]?dl|webrip|hdtv|hdrip|bluray|brrip|dvdrip|x26[45]|hevc|h[\s._]?26[45]|10bit|"
    r"aac\d*|ddp\d*|esubs?|zee5|hotstar|sonyliv|voot|jiocinema|sunnxt|mxplayer|netflix|amzn|dsnp|nf)(?![a-z0-9])",
    re.I,
)

LANGS = {
    "hindi": "Hindi", "hin": "Hindi", "हिंदी": "Hindi", "हिन्दी": "Hindi",
    "marathi": "Marathi", "मराठी": "Marathi",
    "tamil": "Tamil", "telugu": "Telugu", "malayalam": "Malayalam", "kannada": "Kannada",
    "bengali": "Bengali", "bangla": "Bengali", "punjabi": "Punjabi", "gujarati": "Gujarati",
    "urdu": "Urdu", "bhojpuri": "Bhojpuri", "odia": "Odia", "assamese": "Assamese",
    "english": "English", "eng": "English", "korean": "Korean", "japanese": "Japanese",
    "chinese": "Chinese", "turkish": "Turkish", "thai": "Thai", "spanish": "Spanish",
}
LANG = re.compile(
    r"(?<![a-z0-9])(" + "|".join(re.escape(k) for k in sorted(LANGS, key=len, reverse=True)) + r")(?![a-z0-9])",
    re.I,
)

EXT = re.compile(r"\.(mkv|mp4|avi|mov|webm|m4v|ts|flv|wmv|mp3|m4a|flac|zip|rar|7z|srt|pdf|apk)$", re.I)
_URL = re.compile(
    r"(?:https?://|www\.)\S+|@\w+|\b[\w-]+\.(?:com|net|org|xyz|club|vip|site|fun|pw|lol|cc|ws|top)\b",
    re.I,
)
_LEAD_BRACKET = re.compile(r"^\s*(?:[\[\(\{][^\]\)\}]*[\]\)\}]\s*)+")
STOP = {"serial", "series", "episode", "episodes", "download", "watch", "online", "free", "full", "hd", "tv", "show"}


# --------------------------------------------------------------------------- caption / file-name format
HANDLE = "@As_Official_0"
SIGN = "-𝐴𝑁𝑆𝐻𝑈𝐿"  # -𝐴𝑁𝑆𝐻𝑈𝐿 (math italic)
_OLD_HANDLE = re.compile(r"@As_Official_(?:Channel|\d+)", re.I)
_ANY_HANDLE = re.compile(r"@\w+(?=[\s]|$)")
_LEAD_JUNK = re.compile(r"^[\s_\-.]+")


def format_name(name):
    """Any file name -> '@As_Official_0\n<clean name>-𝐴𝑁𝑆𝐻𝑈𝐿.mkv'.

    * old handles (@As_Official_001, @As_Official_Channel ...) are replaced by @As_Official_0
    * '_' becomes a space; no '_' '-' '.' is left at the start of the name
    * the signature is added only if ANSHUL (plain or italic) is not already somewhere in the name
    """
    name = (name or "").strip()
    m = EXT.search(name)
    ext = m.group(0) if m else ""
    base = name[: m.start()] if m else name
    base = _OLD_HANDLE.sub(" ", base)
    base = _ANY_HANDLE.sub(" ", base)
    base = _JOIN_TAG.sub(" ", base)  # "Join:-" promo prefix
    base = base.replace("_", " ")
    base = re.sub(r"\s+", " ", base).strip()
    base = _LEAD_JUNK.sub("", base).strip()
    has_sign = "ANSHUL" in unicodedata.normalize("NFKC", base).upper()
    if not has_sign:
        base = base.rstrip(" -_.") + SIGN
    return f"{HANDLE}\n{base}{ext or '.mkv'}"


def _pre(name):
    name = EXT.sub("", name or "")
    name = _URL.sub(" ", name)
    name = _LEAD_BRACKET.sub("", name)
    return re.sub(r"[_\[\]\(\)\{\}|~+,;!\"'`*]", " ", name)  # 1:1 char replacement


def _extract(s):
    """Find season/episode/date/quality/year/language inside s.

    Returns (fields, spans). spans = [(start, end)] of everything that was matched,
    so the caller can cut the title in front of the first marker.
    """
    spans = []
    out = {}
    work = s

    def blank(m):
        nonlocal work
        spans.append((m.start(), m.end()))
        work = work[: m.start()] + " " * (m.end() - m.start()) + work[m.end():]

    # 1) air date (daily serials: "27th November 2026", "2026-11-27", "27.11.2026")
    found = False
    for rx, kind in ((DATE_TXT, "txt"), (DATE_ISO, "iso"), (DATE_DMY, "dmy")):
        for m in rx.finditer(work):
            try:
                if kind == "txt":
                    d = date(int(m.group(3)), _MONTHS.index(m.group(2).lower()) + 1, int(m.group(1)))
                elif kind == "iso":
                    d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                else:
                    d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                continue
            out["air_date"] = d.isoformat()
            out["year"] = d.year
            blank(m)
            found = True
            break
        if found:
            break

    # 2) season / episode
    m = SXE.search(work)
    if m:
        out["season"], out["episode"] = int(m.group(1)), int(m.group(2))
        blank(m)
    else:
        m = SEASON.search(work)
        if m:
            out["season"] = int(m.group(1))
            blank(m)
        m = EPISODE.search(work)
        if m:
            out["episode"] = int(m.group(1))
            blank(m)
        if "season" not in out and "episode" not in out:
            m = XFMT.search(work)
            if m:
                out["season"], out["episode"] = int(m.group(1)), int(m.group(2))
                blank(m)

    # 3) quality
    m = RES.search(work)
    if m:
        q = m.group(1).lower()
        out["quality"] = "2160p" if q == "4k" else q
        blank(m)

    # 4) year
    if "year" not in out:
        m = YEAR.search(work)
        if m:
            out["year"] = int(m.group(1))
            blank(m)

    # 5) languages
    langs = []
    for m in list(LANG.finditer(work)):
        name = LANGS[m.group(1).lower()] if m.group(1).lower() in LANGS else LANGS.get(m.group(1))
        if name and name not in langs:
            langs.append(name)
        blank(m)
    if langs:
        out["language"] = langs

    # 6) source / codec tags (only used to cut the title)
    for m in list(SRC.finditer(work)):
        blank(m)

    return out, spans


def parse_filename(name, caption=""):
    """File name -> searchable document fields."""
    s1 = _pre(name)
    fields, spans = _extract(s1)
    s2 = re.sub(r"[.\-:]", " ", s1)  # same length as s1
    cut = min((a for a, _ in spans), default=len(s2))
    title = re.sub(r"\s+", " ", s2[:cut]).strip()
    if not title:
        title = re.sub(r"\s+", " ", s2).strip()
    toks = words(s2)
    toks += [l.lower() for l in fields.get("language", [])]
    if fields.get("quality"):
        toks.append(fields["quality"])
    if caption:
        toks += words(caption[:300])
    doc = {
        "title": title,
        "title_key": " ".join(words(title)),
        "tokens": list(dict.fromkeys(toks))[:60],
    }
    doc.update(fields)
    return doc


def parse_query(text):
    """User query -> (title_words, filters). 'anupamaa s01e05 720p hindi' works."""
    s1 = _pre(text)
    fields, spans = _extract(s1)
    work = list(re.sub(r"[.\-:]", " ", s1))
    for a, b in spans:
        for i in range(a, b):
            work[i] = " "
    ws = words("".join(work))
    if len(ws) > 1:
        ws = [w for w in ws if w not in STOP] or ws
    flt = {k: fields[k] for k in ("season", "episode", "quality", "year", "air_date") if k in fields}
    if fields.get("language"):
        flt["language"] = fields["language"]
    return ws, flt


def build_doc(msg, media, ftype):
    """Pyrogram message -> mongo document (stored in the files collection)."""
    caption = (msg.caption or "") if hasattr(msg, "caption") else ""
    name = getattr(media, "file_name", None)
    if not name:
        first = caption.strip().splitlines()[0] if caption.strip() else ""
        name = first[:120] or f"{ftype}_{msg.id}"
    doc = {
        "_id": media.file_unique_id,
        "file_id": media.file_id,
        "file_name": name,
        "file_size": getattr(media, "file_size", 0) or 0,
        "file_type": ftype,
        "mime": getattr(media, "mime_type", None),
        "caption": caption[:300],
        "chat_id": msg.chat.id,
        "msg_id": msg.id,
        "ts": time.time(),
    }
    doc.update(parse_filename(name, caption))
    return doc


# --------------------------------------------------------------------------- spell check
def norm_key(text):
    return " ".join(words(text))


def suggest_titles(query, keys, titles, limit=5):
    """keys = normalised titles, titles = display titles (same order)."""
    q = norm_key(query)
    if not q or not keys:
        return []
    try:
        from rapidfuzz import fuzz, process

        res = process.extract(q, keys, scorer=fuzz.WRatio, limit=limit + 3, score_cutoff=72)
        idxs = [i for _k, _s, i in res]
    except ImportError:  # slower stdlib fallback
        close = difflib.get_close_matches(q, keys, n=limit + 3, cutoff=0.65)
        pos = {k: i for i, k in enumerate(keys)}
        idxs = [pos[k] for k in close]
    out = []
    for i in idxs:
        if keys[i] != q and titles[i] not in out:
            out.append(titles[i])
    return out[:limit]


class TitleCache:
    def __init__(self):
        self.keys, self.titles, self.updated = [], [], 0.0

    def set(self, mapping):
        self.keys = list(mapping.keys())
        self.titles = [mapping[k] for k in self.keys]
        self.updated = time.time()

    async def suggest(self, query, limit=5):
        return await asyncio.to_thread(suggest_titles, query, self.keys, self.titles, limit)


titles_cache = TitleCache()


# --------------------------------------------------------------------------- shortener
async def _get(api):
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.get(api) as r:
            return (await r.text()).strip()


def _parse_link(text, keys):
    try:
        data = json.loads(text)
        for k in keys:
            if isinstance(data, dict) and data.get(k):
                return str(data[k])
        return None
    except ValueError:
        return text if text.startswith("http") else None


async def shorten_one(domain, api_key, url):
    """One shortener -> short link, or None when it is down / returns nothing usable."""
    try:
        text = await _get(f"https://{domain}/api?api={api_key}&url={quote_plus(url)}")
        link = _parse_link(text, ("shortenedUrl", "shortlink", "short_url"))
        if link and link != url:
            return link
        log.warning("shortener %s gave no link. Reply was: %s", domain, text[:200])
        return None
    except Exception as e:
        log.warning("shortener %s failed: %s", domain, e)
        return None


async def shorten_debug(domain, api_key, url):
    """Like shorten_one but returns (link, reason) - used by /testshort."""
    try:
        text = await _get(f"https://{domain}/api?api={api_key}&url={quote_plus(url)}")
    except Exception as e:
        return None, f"could not reach the site: {e}"
    link = _parse_link(text, ("shortenedUrl", "shortlink", "short_url"))
    if link and link != url:
        return link, "ok"
    return None, f"no link in reply: {text[:150]}"


_protect_col = None


def _links():
    global _protect_col
    if _protect_col is None:
        from motor.motor_asyncio import AsyncIOMotorClient

        _protect_col = AsyncIOMotorClient(Config.PROTECT_MONGO_URI, serverSelectionTimeoutMS=8000)[Config.PROTECT_DB].links
    return _protect_col


def _owner():
    return Config.PROTECT_OWNER or (sorted(Config.ADMINS)[0] if Config.ADMINS else 0)


async def protect_register(short_url, orig, via, jtok):
    """Save one link in the protection site's `links` collection (same fields the protection bot writes)
    and return the secure link https://<site>/<id>. Returns None on any failure."""
    if not Config.PROTECT_ON:
        return None
    import secrets
    import string
    from datetime import datetime, timezone

    col = _links()
    alphabet = string.ascii_letters + string.digits
    now = datetime.now(timezone.utc)
    for _ in range(5):
        sid = "".join(secrets.choice(alphabet) for _ in range(6))
        try:
            await col.insert_one({
                "_id": sid, "url": short_url, "orig": orig, "via": via, "owner": _owner(),
                "clicks": 0, "views": 0, "uniques": 0, "created": now, "updated": now, "deleted": False,
                "jtok": jtok, "tgurl": orig,
            })
            return f"{Config.PROTECT_BASE_URL}/{sid}"
        except Exception as e:
            if "duplicate" in str(e).lower() or "E11000" in str(e):
                continue
            log.warning("protect insert failed: %s", e)
            return None
    return None


async def protected_link(raw, domain, api_key):
    """raw (a t.me link) -> shortener -> protection site. Returns the final link, or None if the shortener failed.
    If protection is on but fails, the plain short link is returned (the user is never blocked)."""
    import secrets

    jtok = secrets.token_urlsafe(9) if Config.PROTECT_ON else None
    inner = f"{Config.PROTECT_BASE_URL}/j/{jtok}" if jtok else raw   # protection site's own 'open Telegram' page
    short = await shorten_one(domain, api_key, inner)
    if not short:
        return None
    if jtok:
        return await protect_register(short, raw, domain, jtok) or short
    return short


async def shorten(url):
    """Failover: first shortener that works. Never blocks the user - returns the plain url if all are down."""
    for domain, key in Config.SHORTENER_LIST:
        link = await shorten_one(domain, key, url)
        if link:
            return link
    return url


# --------------------------------------------------------------------------- posters
def make_poster(raw):
    """Image bytes -> (poster_jpeg, thumb_jpeg). Poster <= 1280px, thumbnail <= 320px (Telegram thumb limit 200 KB)."""
    try:
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(raw)).convert("RGB")

        def enc(size, quality):
            c = img.copy()
            c.thumbnail((size, size))
            out = io.BytesIO()
            c.save(out, "JPEG", quality=quality, optimize=True)
            return out.getvalue()

        return enc(1280, 85), enc(320, 80)
    except Exception as e:
        log.warning("poster resize failed: %s", e)
        return raw, raw


# --------------------------------------------------------------------------- missing-episode report
def _ranges(nums):
    """[1,2,3,7,9,10] -> '1-3, 7, 9-10'"""
    nums = sorted(nums)
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ", ".join(out)


def _qkey(q):
    try:
        return (0, -int(str(q).rstrip("p")))
    except ValueError:
        return (1, 0)


def missing_report(rows, no_episode=None):
    """rows: [{'k': title_key, 't': title, 's': season|None, 'q': quality|None, 'e': episode}]
    no_episode: {title_key: count of files that have no episode number (e.g. date-only names)}

    For every title + season the range is lowest..highest episode found (in any quality).
    Returns a list of text blocks (one per title/season) and a dict of totals.
    """
    no_episode = no_episode or {}
    tree = {}
    names = {}
    for r in rows:
        if r.get("e") is None:
            continue
        names.setdefault(r["k"], r.get("t") or r["k"])
        tree.setdefault(r["k"], {}).setdefault(r.get("s") or 1, {}).setdefault(r.get("q") or "unknown", set()).add(int(r["e"]))
    blocks, gaps = [], 0
    for key in sorted(tree, key=lambda x: names[x].lower()):
        for season in sorted(tree[key]):
            by_q = tree[key][season]
            allep = set().union(*by_q.values())
            lo, hi = min(allep), max(allep)
            full = set(range(lo, hi + 1))
            lines = [f"\U0001F4FA {names[key]} \u2014 S{season:02d} (E{lo}\u2013E{hi}, {len(allep)} found)"]
            none_at_all = full - allep
            if none_at_all:
                gaps += len(none_at_all)
                lines.append(f"  \u274C Missing in every quality: {_ranges(none_at_all)}")
            for q in sorted(by_q, key=_qkey):
                miss = (full - by_q[q]) - none_at_all
                gaps += len(miss)
                tail = f" \u00b7 only missing here: {_ranges(miss)}" if miss else " \u00b7 complete"
                lines.append(f"  {q}: {len(by_q[q])} eps{tail}")
            if none_at_all == set() and all(not ((full - v) - none_at_all) for v in by_q.values()):
                lines.append("  \u2705 Nothing missing")
            if no_episode.get(key) and season == min(tree[key]):
                lines.append(f"  \u2139\ufe0f {no_episode[key]} file(s) have no episode number (date-only names)")
            blocks.append("\n".join(lines))
    return blocks, {"titles": len(tree), "seasons": len(blocks), "gaps": gaps}


def msg_link(chat_id, msg_id):
    """Telegram link to a post in a (private) channel/supergroup; "" if it cannot be built."""
    c = str(chat_id or "")
    if c.startswith("-100") and msg_id:
        return f"https://t.me/c/{c[4:]}/{msg_id}"
    return ""


_ALL_HANDLES = re.compile(r"@\w+")
_JOIN_TAG = re.compile(r"\bjoin\s*[:\-\u2013\u2014]+", re.I)


def display_name(name):
    """File name for search buttons: no @handles, no 'Join:-', no links, no leading junk."""
    name = _URL.sub(" ", name or "")
    name = _ALL_HANDLES.sub(" ", name)
    name = _JOIN_TAG.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return _LEAD_JUNK.sub("", name).strip() or (name or "file")


def upi_link(price, upi_id, name, oid):
    """upi://pay link with the amount already filled in. price is text like "Rs 29"."""
    m = re.search(r"\d+(?:\.\d+)?", price or "")
    amount = f"&am={float(m.group(0)):.2f}" if m else ""
    return f"upi://pay?pa={upi_id}&pn={quote(name)}{amount}&cu=INR&tn={quote('Order ' + oid)}"


def make_qr(data):
    """PNG QR code of `data` as a BytesIO, or None if the 'segno' package is missing."""
    try:
        import segno

        buf = io.BytesIO()
        segno.make(data, error="m").save(buf, kind="png", scale=10, border=4)
        buf.seek(0)
        buf.name = "upi_qr.png"
        return buf
    except Exception as e:
        logging.getLogger("utils").warning("could not make QR code: %s", e)
        return None
