"""Central configuration.

Everything is read from environment variables (or a local .env file).
Feature switches here are only the *defaults*; admins change them live from
the /settings menu and the choice is stored in MongoDB.
"""
import hashlib
import os
import re

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # .env support is optional
    pass


def _s(name, default=""):
    return os.environ.get(name, default).strip()


def _i(name, default=0):
    try:
        return int(_s(name) or default)
    except ValueError:
        return default


def _b(name, default=False):
    v = _s(name)
    if not v:
        return default
    return v.lower() in {"1", "true", "yes", "on", "y"}


def _ints(name):
    out = []
    for part in re.split(r"[,\s]+", _s(name)):
        if part.lstrip("-").isdigit():
            out.append(int(part))
    return out


# (key, label, default) -- order = order in the settings menu
FEATURES = [
    ("group_search", "Group search", True),
    ("pm_search", "PM search", True),
    ("spell_check", "Spell check", True),
    ("poster", "Serial poster in results", True),
    ("poster_file", "Poster cover with files", True),
    ("video_cover", "Poster as video cover (Telegram cover)", False),
    ("stream", "Stream / download links", False),
    ("clone", "Clone bot creation", False),
    ("multi_db", "Multiple database", False),
    ("premium", "Premium plans", False),
    ("referral", "Referral premium", False),
    ("force_sub", "Force subscribe", False),
    ("join_request", "Request-to-join approval", False),
    ("auto_approve", "Auto-approve join requests", False),
    ("shortener", "URL shortener", False),
    ("token_verify", "Token verification", False),
    ("auto_delete_pm", "Auto delete in PM", True),
    ("auto_delete_group", "Auto delete search results in groups", True),
    ("request", "Serial requests (/request)", True),
    ("follow", "Follow serials - new episode alerts (/follow)", True),
]


class Config:
    # ---- Telegram
    API_ID = _i("API_ID")
    API_HASH = _s("API_HASH")
    BOT_TOKEN = _s("BOT_TOKEN")
    ADMINS = set(_ints("ADMINS"))
    WORKERS = _i("WORKERS", 16)
    COLOR_BUTTONS = _b("COLOR_BUTTONS", True)  # green/blue/red control buttons (needs Pyrofork with KeyboardButtonStyle)
    LONG_TITLE_LEN = _i("LONG_TITLE_LEN", 20)  # serial names longer than this get the compact episode-first button label
    SERIAL_MERGE_MIN = _i("SERIAL_MERGE_MIN", 20)  # a serial with this many files can absorb clip/promo titles in /serials
    IN_MEMORY = _b("SESSION_IN_MEMORY", True)  # True = no session file (good for Heroku/Render)

    # ---- MongoDB (primary + optional overflow databases)
    DATABASE_URIS = [
        u
        for u in (
            _s("DATABASE_URI"),
            _s("DATABASE_URI2"),
            _s("DATABASE_URI3"),
            _s("DATABASE_URI4"),
            _s("DATABASE_URI5"),
        )
        if u
    ]
    DATABASE_NAME = _s("DATABASE_NAME", "tvserial_bot")
    DB_SIZE_LIMIT_MB = _i("DB_SIZE_LIMIT_MB", 450)  # switch to next DB after this (Atlas free = 512)

    # ---- Channels (numeric ids like -1001234567890)
    FILE_CHANNELS = _ints("FILE_CHANNELS")
    LOG_CHANNEL = _i("LOG_CHANNEL")
    INDEX_NOTIFY = _b("INDEX_NOTIFY", True)  # message to LOG_CHANNEL (or admins) when a new file is auto-indexed
    BIN_CHANNEL = _i("BIN_CHANNEL")  # private channel used for stream/download links
    FORCE_SUB_CHANNELS = _ints("FORCE_SUB_CHANNELS")

    # ---- Groups where the bot is allowed to work (comma separated ids)
    ALLOWED_GROUPS = set(_ints("ALLOWED_GROUPS"))

    # ---- Web server (stream/download + health check)
    URL = _s("URL").strip().rstrip("/")  # public base url, e.g. https://mybot.onrender.com
    if URL and not URL.startswith(("http://", "https://")):
        URL = "https://" + URL  # tolerate "mybot.onrender.com" without the scheme
    PORT = _i("PORT", 8080)
    SECRET_KEY = _s("SECRET_KEY") or hashlib.sha256(_s("BOT_TOKEN").encode()).hexdigest()

    # ---- Search behaviour
    PER_PAGE = _i("PER_PAGE", 10)
    MAX_SESSIONS = _i("MAX_SESSIONS", 300)  # search result sessions kept in RAM (lower on small hosts)
    MAX_RESULTS = _i("MAX_RESULTS", 500)  # cap per query, keeps 1 lakh+ DB fast
    SPELL_LIMIT = _i("SPELL_LIMIT", 5)

    # ---- Shortener + verification
    SHORTENER_URL = _s("SHORTENER_URL")  # e.g. shrinkme.io
    SHORTENER_API = _s("SHORTENER_API")
    # several shorteners: SHORTENERS="vplink.in|APIKEY1,liteshort.com|APIKEY2,shrinkme.io|APIKEY3"
    # (SHORTENER_URL/SHORTENER_API above is added as the first one if SHORTENERS does not already list it)
    SHORTENERS = _s("SHORTENERS")
    # link protection = your AS OFFICIAL protection site (same MongoDB `links` collection as the protection bot)
    PROTECT_MONGO_URI = _s("PROTECT_MONGO_URI")          # the protection bot's MONGO_URI
    PROTECT_DB = _s("PROTECT_DB", "antibypass")          # its DB_NAME
    PROTECT_BASE_URL = _s("PROTECT_BASE_URL").rstrip("/")  # e.g. https://as-official-28.vercel.app
    PROTECT_OWNER = _i("PROTECT_OWNER", 0)               # Telegram id the links are saved under (default: first ADMINS id)
    PROTECT_ON = bool(PROTECT_MONGO_URI and PROTECT_BASE_URL)
    SHORTENER_LIST = []

    for _part in re.split(r"[,\n]+", SHORTENERS):
        if "|" in _part:
            _d, _k = _part.split("|", 1)
            _d = re.sub(r"^www\.", "", re.sub(r"^\s*https?://", "", _d.strip(), flags=re.I).split("/")[0].strip().lower())
            if _d and _k.strip():
                SHORTENER_LIST.append((_d, _k.strip()))
    _u = re.sub(r"^www\.", "", re.sub(r"^\s*https?://", "", SHORTENER_URL, flags=re.I).split("/")[0].strip().lower())
    if _u and SHORTENER_API and _u not in [d for d, _ in SHORTENER_LIST]:
        SHORTENER_LIST.insert(0, (_u, SHORTENER_API))
    VERIFY_HOURS = _i("VERIFY_HOURS", 12)
    VERIFY_MIN_SECONDS = _i("VERIFY_MIN_SECONDS", 15)  # faster than this = bypass
    VERIFY_TUTORIAL = _s("VERIFY_TUTORIAL")

    # ---- Premium / referral
    FREE_DAILY_LIMIT = _i("FREE_DAILY_LIMIT", 10)  # files per day for free users (0 = unlimited)
    # name, validity (days), price text, files per day, files in total for the whole plan
    PLANS = [
        {"name": "1 Week", "days": 7, "price": "Rs 29", "daily": 30, "total": 180, "emoji": "🥉", "badge": ""},
        {"name": "1 Month", "days": 30, "price": "Rs 79", "daily": 50, "total": 1000, "emoji": "🥈", "badge": "🔥 Most popular"},
        {"name": "3 Months", "days": 90, "price": "Rs 199", "daily": 70, "total": 4000, "emoji": "👑", "badge": "💰 Best value"},
    ]
    PAYMENT_INFO = _s("PAYMENT_INFO", "Contact the admin to buy a plan.")
    UPI_ID = _s("UPI_ID", "asofficial0@axl")  # shown to buyers
    REQUEST_CHANNEL = _i("REQUEST_CHANNEL", 0)  # where /request messages go (falls back to the admins' PM)
    REQUEST_DAILY_LIMIT = _i("REQUEST_DAILY_LIMIT", 3)
    FOLLOW_LIMIT = _i("FOLLOW_LIMIT", 20)  # serials one user can follow
    FOLLOW_DELAY_SECONDS = _i("FOLLOW_DELAY_SECONDS", 90)  # wait so all qualities of an episode are uploaded first
    GROUP_DELETE_SECONDS = _i("GROUP_DELETE_SECONDS", 600)  # group search results are deleted after this
    LIST_MIN_FILES = _i("LIST_MIN_FILES", 3)  # public /list page hides titles with fewer files
    UPI_NAME = _s("UPI_NAME", "AS Official")  # payee name shown in the UPI app when the QR / pay link is opened
    ADMIN_CONTACT = _s("ADMIN_CONTACT", "iTS_Anshul_28").lstrip("@").replace("https://t.me/", "")  # support / payment help
    REFERRAL_TARGET = _i("REFERRAL_TARGET", 5)  # invites needed
    REFERRAL_REWARD_DAYS = _i("REFERRAL_REWARD_DAYS", 7)

    # ---- Misc
    AUTO_DELETE_SECONDS = _i("AUTO_DELETE_SECONDS", 600)  # private chat delivery
    MAX_RENAME_SIZE_MB = _i("MAX_RENAME_SIZE_MB", 1000)
    MAX_CONCURRENT_RENAMES = _i("MAX_CONCURRENT_RENAMES", 2)
    MAX_CLONES_PER_USER = _i("MAX_CLONES_PER_USER", 1)
    SUPPORT_CHAT = _s("SUPPORT_CHAT")  # https://t.me/....
    GROUP_LINK = _s("GROUP_LINK")  # search group shown in the "PM search is off" message (falls back to SUPPORT_CHAT)
    # accept '@name', 't.me/name' or full link
    for _n in ("SUPPORT_CHAT", "GROUP_LINK"):
        _v = locals()[_n].strip()
        if _v.startswith("@"):
            _v = "https://t.me/" + _v[1:]
        elif _v.lower().startswith(("t.me/", "telegram.me/")):
            _v = "https://" + _v
        locals()[_n] = _v
    SUPPORT_CHAT, GROUP_LINK = locals()["SUPPORT_CHAT"], locals()["GROUP_LINK"]
    GROUP_BUTTON_TEXT = _s("GROUP_BUTTON_TEXT", "📝 REQUEST HERE")
    PM_OFF_TEXT = _s("PM_OFF_TEXT").replace("\\n", "\n")  # optional custom HTML text; {name} and {button} are replaced
    JOIN_BUTTON_URL = _s("JOIN_BUTTON_URL", "https://t.me/As_Official_0")  # button under every file ("" = none)
    JOIN_BUTTON_TEXT = _s("JOIN_BUTTON_TEXT", "📢 Join Channel")
    UPDATES_CHANNEL = _s("UPDATES_CHANNEL")
    FILE_CAPTION = _s(
        "FILE_CAPTION",
        "<b>{file_name}</b>\n\n📦 Size: {file_size}",
    ).replace("\\n", "\n")

    DEFAULT_FEATURES = {
        key: _b(f"FEATURE_{key.upper()}", default) for key, _label, default in FEATURES
    }

    @classmethod
    def missing(cls):
        miss = []
        if not cls.API_ID:
            miss.append("API_ID")
        if not cls.API_HASH:
            miss.append("API_HASH")
        if not cls.BOT_TOKEN:
            miss.append("BOT_TOKEN")
        if not cls.ADMINS:
            miss.append("ADMINS")
        if not cls.DATABASE_URIS:
            miss.append("DATABASE_URI")
        return miss
