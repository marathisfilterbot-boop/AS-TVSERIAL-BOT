"""MongoDB layer (Motor).

* The first DATABASE_URI is the "meta" database: users, chats, settings, filters...
* Every DATABASE_URI also stores indexed files. With the multi_db feature ON,
  new files go to the first database that is still below DB_SIZE_LIMIT_MB;
  searches always read from all databases in parallel.
"""
import asyncio
import logging
import re
import secrets
import time
from datetime import datetime, timezone

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import BulkWriteError

from config import Config
from utils import norm_key, words

log = logging.getLogger("db")

GLOBAL = 0  # chat_id used for global filters
LITE = {
    "file_name": 1, "file_size": 1, "season": 1, "episode": 1, "quality": 1,
    "language": 1, "year": 1, "title": 1, "air_date": 1, "file_type": 1, "title_key": 1,
}


def today():
    """Date used for the daily file counter - changes at midnight Indian time (UTC+5:30)."""
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + 19800))


def build_query(words, flt):
    q = {}
    conds = []
    for w in words[:8]:
        if w.isdigit() and len(w) <= 4:
            # a bare number may be an episode number ("anupama 172" -> S01E172 / Ep 172 / 172)
            conds.append({"$or": [{"tokens": w}, {"episode": int(w)}]})
        else:
            conds.append({"tokens": {"$regex": "^" + re.escape(w)}})
    if conds:
        q["$and"] = conds
    for k in ("season", "episode", "year", "quality", "air_date"):
        if flt.get(k) is not None:
            q[k] = flt[k]
    if flt.get("language"):
        q["language"] = {"$all": list(flt["language"])}
    return q


_QUAL_STOP = re.compile(r"^(\d{3,4}p|4k|uhd|hd|hdrip|webrip|web|webdl|hdtv|zee5|sonyliv|jiocinema|hotstar|x264|x265|hevc|hindi|marathi)$")


def _code_like(key):
    """'0 6 4z5922558' - every word is a number/code and there is no real word in it."""
    toks = key.split()
    return bool(toks) and all(any(c.isdigit() for c in t) for t in toks)


def _name_after_episode(fname):
    """'0_6_4Z5922558_S01E159_Sanai_Chaughade_Heated_720p.mkv' -> words after the SxxEyy marker (until quality)."""
    m = re.search(r"s\d{1,2}[ ._-]?e\d{1,4}[ ._-]+(.+)", fname or "", re.I)
    out = []
    for w in words(m.group(1) if m else ""):
        if _QUAL_STOP.match(w):
            break
        out.append(w)
    return " ".join(out)


def fold_titles(raw, min_parent):
    """raw: {key: (title, files, sample_file_name)} -> ({key: (title, files)}, {key: [folded title keys]}).
    A small title folds into the biggest serial whose name it starts with ("<serial> <episode title>"),
    or - for code-only titles - whose name follows the SxxEyy marker in the file name."""
    parents = sorted((k for k, v in raw.items() if v[1] >= min_parent), key=len, reverse=True)
    out = {k: [v[0], v[1]] for k, v in raw.items()}
    members = {k: [k] for k in raw}  # row key -> every title key that row stands for
    for k, (t, n, fname) in raw.items():
        if n >= min_parent:
            continue
        probe = _name_after_episode(fname) if _code_like(k) else k
        parent = next((p for p in parents if p != k and (probe + " ").startswith(p + " ")), None)
        if parent:
            out[parent][1] += n
            members[parent].append(k)
            del out[k], members[k]
    return {k: (v[0], v[1]) for k, v in out.items()}, members


class Database:
    def __init__(self):
        self.clients = []
        self.file_dbs = []
        self.meta = None
        self.features = dict(Config.DEFAULT_FEATURES)
        self.banned_users, self.banned_chats, self.channels = set(), set(), set()
        self.known_users, self.known_chats = set(), set()
        self._fkw = {}
        self.poster_map = {}   # normalised serial name -> poster id
        self.poster_meta = {}  # poster id -> {"title", "info"}
        self._size_cache = {}
        self._full = set()

    # ------------------------------------------------------------------ setup
    async def connect(self):
        for uri in Config.DATABASE_URIS:
            c = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=15000)
            self.clients.append(c)
            self.file_dbs.append(c[Config.DATABASE_NAME])
        self.meta = self.file_dbs[0]
        await self.meta.command("ping")
        await asyncio.gather(*[self._file_indexes(d) for d in self.file_dbs])
        m = self.meta
        await m.deletes.create_index("when")
        await m.verify.create_index("ts", expireAfterSeconds=86400)
        await m.join_requests.create_index("ts", expireAfterSeconds=30 * 86400)
        await m.filters.create_index("chat_id")
        await m.users.create_index("premium_until", sparse=True)
        await m.searches.create_index("n")
        await self.load_settings()
        await self.load_plans()
        log.info("MongoDB connected: %d database(s)", len(self.file_dbs))

    async def _file_indexes(self, d):
        f = d.files
        for key in ("tokens", "title_key", "chat_id", "language", "year", "quality", "air_date", "episode", "ts"):
            await f.create_index(key)

    async def load_settings(self):
        doc = await self.meta.settings.find_one({"_id": "features"}) or {}
        self.features = {**Config.DEFAULT_FEATURES, **doc.get("v", {})}
        self.banned_users = {d["_id"] async for d in self.meta.banned_users.find({}, {"_id": 1})}
        self.banned_chats = {d["_id"] async for d in self.meta.banned_chats.find({}, {"_id": 1})}
        for ch in Config.FILE_CHANNELS:
            await self.meta.channels.update_one({"_id": ch}, {"$setOnInsert": {"title": str(ch)}}, upsert=True)
        self.channels = {d["_id"] async for d in self.meta.channels.find({}, {"_id": 1})}
        await self.reload_posters()

    # ------------------------------------------------------------------ feature flags
    def on(self, key):
        return bool(self.features.get(key, False))

    async def set_feature(self, key, value):
        self.features[key] = bool(value)
        await self.meta.settings.update_one({"_id": "features"}, {"$set": {f"v.{key}": bool(value)}}, upsert=True)

    # ------------------------------------------------------------------ users
    async def touch_user(self, uid, name=""):
        """True if the user is new."""
        if uid in self.known_users:
            return False
        self.known_users.add(uid)
        r = await self.meta.users.update_one(
            {"_id": uid}, {"$setOnInsert": {"name": name, "joined": time.time()}}, upsert=True
        )
        return r.upserted_id is not None

    async def get_user(self, uid):
        return await self.meta.users.find_one({"_id": uid}) or {}

    async def set_user(self, uid, **fields):
        await self.meta.users.update_one({"_id": uid}, {"$set": fields}, upsert=True)

    async def unset_user(self, uid, *fields):
        await self.meta.users.update_one({"_id": uid}, {"$unset": {f: "" for f in fields}})

    async def user_ids(self):
        return [d["_id"] async for d in self.meta.users.find({}, {"_id": 1})]

    async def user_rows(self):
        return [d async for d in self.meta.users.find({}, {"name": 1, "premium_until": 1})]

    async def remove_user(self, uid):
        self.known_users.discard(uid)
        await self.meta.users.delete_one({"_id": uid})

    # ------------------------------------------------------------------ premium / limits / referral
    @staticmethod
    def is_premium(udoc):
        return (udoc or {}).get("premium_until", 0) > time.time()

    @staticmethod
    def daily_count(udoc):
        d = (udoc or {}).get("daily") or {}
        return d.get("n", 0) if d.get("d") == today() else 0

    async def bump_daily(self, uid, n=1):
        r = await self.meta.users.update_one({"_id": uid, "daily.d": today()}, {"$inc": {"daily.n": n}})
        if r.matched_count == 0:
            await self.meta.users.update_one({"_id": uid}, {"$set": {"daily": {"d": today(), "n": n}}}, upsert=True)

    async def add_premium(self, uid, days):
        """Add days. A running plan keeps its limits; an expired/no plan becomes plain unlimited premium."""
        u = await self.get_user(uid)
        if not self.is_premium(u):
            await self.unset_user(uid, "plan", "plan_left")
        base = max(u.get("premium_until", 0), time.time())
        until = base + days * 86400
        await self.set_user(uid, premium_until=until)
        return until

    async def remove_premium(self, uid):
        await self.unset_user(uid, "premium_until", "plan", "plan_left")

    @staticmethod
    def plan_of(udoc):
        """The configured plan (dict) a user is on, or None (= old-style unlimited premium)."""
        name = (udoc or {}).get("plan")
        return next((p for p in Config.PLANS if p["name"] == name), None)

    async def grant_plan(self, uid, plan, days=None):
        """Start or renew a limited plan. Same plan still running -> days and file quota add up;
        any other plan starts fresh. Returns (valid_until, files_left)."""
        u = await self.get_user(uid)
        days = days or plan["days"]
        if self.is_premium(u) and u.get("plan") == plan["name"]:
            until = u["premium_until"] + days * 86400
            left = max(u.get("plan_left", 0), 0) + plan["total"]
        else:
            until = time.time() + days * 86400
            left = plan["total"]
        await self.set_user(uid, premium_until=until, plan=plan["name"], plan_left=left)
        return until, left

    async def use_plan(self, uid, n):
        await self.meta.users.update_one({"_id": uid}, {"$inc": {"plan_left": -n}})

    async def premium_users(self):
        return [d async for d in self.meta.users.find({"premium_until": {"$gt": time.time()}})]

    # ------------------------------------------------------------------ plans edited by an admin from the bot
    async def load_plans(self):
        """Plans saved with /editplan replace the ones in config.py."""
        doc = await self.meta.settings.find_one({"_id": "plans"})
        if doc and doc.get("list"):
            Config.PLANS[:] = doc["list"]

    async def save_plans(self):
        await self.meta.settings.update_one({"_id": "plans"}, {"$set": {"list": list(Config.PLANS)}}, upsert=True)

    async def plan_users(self, name):
        """(active members, unfinished orders) of a plan."""
        users = await self.meta.users.count_documents({"plan": name, "premium_until": {"$gt": time.time()}})
        orders = await self.meta.orders.count_documents({"plan": name, "status": {"$in": ["await_proof", "pending"]}})
        return users, orders

    async def rename_plan(self, old, new):
        await self.meta.users.update_many({"plan": old}, {"$set": {"plan": new}})
        await self.meta.orders.update_many({"plan": old}, {"$set": {"plan": new}})

    async def add_plan_files(self, name, diff):
        """Give (or take) files from everybody who is on this plan right now. Returns how many people."""
        r = await self.meta.users.update_many(
            {"plan": name, "premium_until": {"$gt": time.time()}}, {"$inc": {"plan_left": diff}}
        )
        return r.modified_count

    # ------------------------------------------------------------------ serial requests
    async def bump_request(self, uid, limit):
        """True if the user may still send a request today (and counts it)."""
        u = await self.get_user(uid)
        day = today()
        n = u.get("req_n", 0) if u.get("req_day") == day else 0
        if n >= limit:
            return False
        await self.set_user(uid, req_day=day, req_n=n + 1)
        return True

    async def new_request(self, uid, name, chat_id, msg_id, title, key):
        """-> (request id, state). state: 'new', 'joined' (someone asked before, you were added) or 'again'."""
        col = self.meta.requests
        old = await col.find_one({"key": key, "status": "pending"})
        if old:
            if uid in old["uids"]:
                return old["_id"], "again"
            await col.update_one(
                {"_id": old["_id"]},
                {"$addToSet": {"uids": uid}, "$set": {f"where.{uid}": [chat_id, msg_id], f"names.{uid}": name}},
            )
            return old["_id"], "joined"
        rid = "RQ" + secrets.token_hex(3).upper()
        await col.insert_one({
            "_id": rid, "key": key, "title": title, "uids": [uid], "where": {str(uid): [chat_id, msg_id]},
            "names": {str(uid): name}, "status": "pending", "ts": time.time(),
        })
        return rid, "new"

    async def claim_request(self, rid, to_status):
        return await self.meta.requests.find_one_and_update({"_id": rid, "status": "pending"}, {"$set": {"status": to_status, "done": time.time()}})

    async def pending_requests(self):
        return [d async for d in self.meta.requests.find({"status": "pending"}).sort("ts", 1).limit(60)]

    # ------------------------------------------------------------------ follow a serial (new episode alerts)
    async def add_follow(self, uid, key, title):
        """-> 'ok', 'exists' or 'limit'."""
        if await self.meta.follows.find_one({"_id": f"{uid}:{key}"}):
            return "exists"
        if await self.meta.follows.count_documents({"uid": uid}) >= Config.FOLLOW_LIMIT:
            return "limit"
        await self.meta.follows.insert_one({"_id": f"{uid}:{key}", "uid": uid, "key": key, "title": title, "ts": time.time()})
        return "ok"

    async def del_follow(self, uid, key):
        return (await self.meta.follows.delete_one({"_id": f"{uid}:{key}"})).deleted_count

    async def user_follows(self, uid):
        return [d async for d in self.meta.follows.find({"uid": uid}).sort("ts", 1)]

    async def followers_of(self, title_key):
        """Everyone following a serial whose name is this title key or a word-prefix of it."""
        ws = (title_key or "").split()
        prefixes = [" ".join(ws[:i]) for i in range(1, len(ws) + 1)]
        return [d async for d in self.meta.follows.find({"key": {"$in": prefixes}})] if prefixes else []

    # ------------------------------------------------------------------ latest additions
    async def latest_files(self, limit=300):
        async def one(d):
            return await d.files.find(
                {"ts": {"$exists": True}}, {"title": 1, "title_key": 1, "season": 1, "episode": 1, "air_date": 1, "ts": 1}
            ).sort("ts", -1).limit(limit).to_list(limit)

        rows = [x for r in await asyncio.gather(*[one(d) for d in self.file_dbs]) for x in r]
        rows.sort(key=lambda x: x["ts"], reverse=True)
        return rows[:limit]

    async def title_parents(self):
        """{folded clip title key: serial key} - the same folding the /serials list uses."""
        await self.serial_status()
        return {c: k for k, ms in getattr(self, "_ser_members", {}).items() for c in ms if c != k}

    # ------------------------------------------------------------------ plan orders (UPI payments checked by an admin)
    async def new_order(self, uid, name, plan):
        """Open a payment order for a plan (an older unpaid order of the same user is cancelled)."""
        oid = "AS" + secrets.token_hex(3).upper()
        await self.meta.orders.update_many({"uid": uid, "status": "await_proof"}, {"$set": {"status": "cancelled"}})
        await self.meta.orders.insert_one({
            "_id": oid, "uid": uid, "name": name, "plan": plan["name"], "price": plan["price"],
            "status": "await_proof", "ts": time.time(),
        })
        return oid

    async def open_order(self, uid):
        """The user's order that still waits for a payment screenshot (valid for 24 hours)."""
        return await self.meta.orders.find_one(
            {"uid": uid, "status": "await_proof", "ts": {"$gt": time.time() - 86400}}, sort=[("ts", -1)]
        )

    async def claim_order(self, oid, from_status, to_status, **extra):
        """Atomically move an order to a new status. Returns the order (as it was) or None if it was not in from_status."""
        return await self.meta.orders.find_one_and_update(
            {"_id": oid, "status": from_status}, {"$set": {"status": to_status, **extra}}
        )

    async def pending_orders(self):
        return [d async for d in self.meta.orders.find({"status": "pending"}).sort("ts", 1).limit(50)]

    async def register_referral(self, ref_id, new_id):
        """Returns (total_referrals, reward_days_granted)."""
        if ref_id == new_id or not await self.meta.users.find_one({"_id": ref_id}, {"_id": 1}):
            return 0, 0
        await self.set_user(new_id, ref_by=ref_id)
        r = await self.meta.users.find_one_and_update(
            {"_id": ref_id}, {"$inc": {"refs": 1}}, return_document=True
        )
        count = r.get("refs", 1)
        reward = 0
        if Config.REFERRAL_TARGET > 0 and count % Config.REFERRAL_TARGET == 0:
            reward = Config.REFERRAL_REWARD_DAYS
            if self.is_premium(await self.get_user(ref_id)):
                await self.add_premium(ref_id, reward)  # keeps the plan they already have
            else:
                await self.grant_plan(ref_id, Config.PLANS[0], reward)  # smallest plan's limits
        return count, reward

    # ------------------------------------------------------------------ top searches
    async def record_search(self, query):
        key = " ".join(query.lower().split())[:50]
        if key:
            await self.meta.searches.update_one({"_id": key}, {"$inc": {"n": 1}}, upsert=True)

    async def top_searches(self, limit=10):
        return await self.meta.searches.find({}).sort("n", -1).limit(limit).to_list(limit)

    async def record_miss(self, query):
        """Searches that found nothing (to know which serials to add)."""
        key = " ".join(query.lower().split())[:50]
        if key:
            await self.meta.misses.update_one({"_id": key}, {"$inc": {"n": 1}}, upsert=True)

    async def top_misses(self, limit=20):
        return await self.meta.misses.find({}).sort("n", -1).limit(limit).to_list(limit)

    async def duplicate_rows(self):
        """Groups of files with the same title+season+episode+quality+language (over every database)."""
        groups = {}

        async def one(d):
            pipe = [
                {"$match": {"title_key": {"$ne": ""}, "episode": {"$ne": None, "$exists": True}}},
                {"$group": {
                    "_id": {"k": "$title_key", "s": "$season", "e": "$episode", "q": "$quality", "l": "$language"},
                    "t": {"$first": "$title"},
                    "f": {"$push": {"id": "$_id", "name": "$file_name", "size": "$file_size", "chat": "$chat_id", "msg": "$msg_id"}},
                }},
            ]
            async for r in d.files.aggregate(pipe, allowDiskUse=True):
                i = r["_id"]
                key = (i["k"], i.get("s"), i["e"], i.get("q"), tuple(i.get("l") or ()))
                g = groups.setdefault(key, {"t": r["t"], "files": []})
                g["files"].extend(r["f"])

        await asyncio.gather(*[one(d) for d in self.file_dbs])
        out = []
        for (k, s, e, q, l), g in groups.items():
            if len(g["files"]) > 1:
                out.append({"t": g["t"], "s": s, "e": e, "q": q, "l": list(l), "files": g["files"]})
        out.sort(key=lambda x: ((x["t"] or "").lower(), x["s"] or 0, x["e"]))
        return out

    # ------------------------------------------------------------------ chats
    async def touch_chat(self, cid, title="", ctype=""):
        if cid in self.known_chats:
            return False
        self.known_chats.add(cid)
        r = await self.meta.chats.update_one(
            {"_id": cid}, {"$set": {"title": title, "type": ctype}, "$setOnInsert": {"added": time.time()}}, upsert=True
        )
        return r.upserted_id is not None

    async def remove_chat(self, cid):
        self.known_chats.discard(cid)
        await self.meta.chats.delete_one({"_id": cid})

    async def chat_ids(self):
        return [d["_id"] async for d in self.meta.chats.find({}, {"_id": 1})]

    async def chat_rows(self):
        return [d async for d in self.meta.chats.find({})]

    # ------------------------------------------------------------------ bans
    async def ban_user(self, uid, reason=""):
        self.banned_users.add(uid)
        await self.meta.banned_users.update_one({"_id": uid}, {"$set": {"reason": reason, "ts": time.time()}}, upsert=True)

    async def unban_user(self, uid):
        self.banned_users.discard(uid)
        return (await self.meta.banned_users.delete_one({"_id": uid})).deleted_count > 0

    async def ban_chat(self, cid, reason=""):
        self.banned_chats.add(cid)
        await self.meta.banned_chats.update_one({"_id": cid}, {"$set": {"reason": reason, "ts": time.time()}}, upsert=True)

    async def unban_chat(self, cid):
        self.banned_chats.discard(cid)
        return (await self.meta.banned_chats.delete_one({"_id": cid})).deleted_count > 0

    # ------------------------------------------------------------------ manual filters (chat_id 0 = global)
    async def _kws(self, chat_id):
        if chat_id not in self._fkw:
            kws = [d["kw"] async for d in self.meta.filters.find({"chat_id": chat_id}, {"kw": 1})]
            self._fkw[chat_id] = sorted(kws, key=len, reverse=True)
        return self._fkw[chat_id]

    async def add_filter(self, chat_id, kw, data):
        await self.meta.filters.update_one(
            {"_id": f"{chat_id}:{kw}"}, {"$set": {"chat_id": chat_id, "kw": kw, **data}}, upsert=True
        )
        self._fkw.pop(chat_id, None)

    async def del_filter(self, chat_id, kw):
        r = await self.meta.filters.delete_one({"_id": f"{chat_id}:{kw}"})
        self._fkw.pop(chat_id, None)
        return r.deleted_count > 0

    async def clear_filters(self, chat_id):
        await self.meta.filters.delete_many({"chat_id": chat_id})
        self._fkw.pop(chat_id, None)

    async def list_filters(self, chat_id):
        return await self._kws(chat_id)

    async def find_filter(self, chat_id, text):
        low = (text or "").lower()
        for cid in (chat_id, GLOBAL):
            for kw in await self._kws(cid):
                if re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", low):
                    return await self.meta.filters.find_one({"_id": f"{cid}:{kw}"})
        return None

    # ------------------------------------------------------------------ force-sub, join requests, channels
    async def fsub_config(self):
        """(channel ids, {id: {"link": custom invite link, "request": bool}}) - /addfsub channels plus FORCE_SUB_CHANNELS."""
        doc = await self.meta.settings.find_one({"_id": "fsub"}) or {}
        chats = list(dict.fromkeys(Config.FORCE_SUB_CHANNELS + doc.get("chats", [])))
        return chats, {int(k): v for k, v in (doc.get("meta") or {}).items()}

    async def fsub_chats(self):
        return (await self.fsub_config())[0]

    async def add_fsub(self, cid, link="", request=False):
        """Add (or update) a force-sub channel. A custom link and/or request mode is remembered for it."""
        upd = {"$addToSet": {"chats": cid}}
        if link or request:
            upd["$set"] = {f"meta.{cid}": {"link": link, "request": True}}
        else:
            upd["$unset"] = {f"meta.{cid}": ""}
        await self.meta.settings.update_one({"_id": "fsub"}, upd, upsert=True)

    async def del_fsub(self, cid):
        await self.meta.settings.update_one({"_id": "fsub"}, {"$pull": {"chats": cid}, "$unset": {f"meta.{cid}": ""}}, upsert=True)

    async def add_join_request(self, uid, cid):
        await self.meta.join_requests.update_one({"_id": f"{uid}:{cid}"}, {"$set": {"ts": datetime.now(timezone.utc)}}, upsert=True)

    async def del_join_request(self, uid, cid):
        await self.meta.join_requests.delete_one({"_id": f"{uid}:{cid}"})

    async def has_join_request(self, uid, cid):
        return bool(await self.meta.join_requests.find_one({"_id": f"{uid}:{cid}"}, {"_id": 1}))

    async def add_channel(self, cid, title=""):
        self.channels.add(cid)
        await self.meta.channels.update_one({"_id": cid}, {"$set": {"title": title}}, upsert=True)

    async def del_channel(self, cid):
        self.channels.discard(cid)
        return (await self.meta.channels.delete_one({"_id": cid})).deleted_count > 0

    async def list_channels(self):
        return [d async for d in self.meta.channels.find({})]

    # ------------------------------------------------------------------ serial posters
    async def reload_posters(self):
        self.poster_map, self.poster_meta = {}, {}
        async for d in self.meta.posters.find({}, {"keys": 1, "title": 1, "info": 1}):
            for k in d.get("keys", []):
                self.poster_map[k] = d["_id"]
            self.poster_meta[d["_id"]] = {"title": d.get("title", ""), "info": d.get("info", "")}

    def poster_for(self, title_key):
        """Poster id for a serial title (exact name first, then longest prefix match)."""
        if not title_key:
            return None
        pid = self.poster_map.get(title_key)
        if pid:
            return pid
        best = None
        for k, p in self.poster_map.items():
            if len(k) >= 4 and (title_key.startswith(k) or (len(title_key) >= 4 and k.startswith(title_key))):
                if best is None or len(k) > len(best[0]):
                    best = (k, p)
        return best[1] if best else None

    async def set_poster(self, keys, title, photo, thumb, info):
        pid = keys[0]
        # one serial name -> one poster
        await self.meta.posters.update_many({"_id": {"$ne": pid}, "keys": {"$in": keys}}, {"$pull": {"keys": {"$in": keys}}})
        await self.meta.posters.delete_many({"keys": {"$size": 0}})
        await self.meta.posters.replace_one(
            {"_id": pid},
            {"keys": keys, "title": title, "photo": photo, "thumb": thumb, "info": info, "ts": time.time()},
            upsert=True,
        )
        await self.reload_posters()

    async def del_poster(self, key):
        pid = self.poster_map.get(key)
        if not pid:
            return False
        await self.meta.posters.delete_one({"_id": pid})
        await self.reload_posters()
        return True

    async def get_poster(self, pid):
        return await self.meta.posters.find_one({"_id": pid})

    async def list_posters(self):
        return [d async for d in self.meta.posters.find({}, {"title": 1, "keys": 1})]

    # ------------------------------------------------------------------ clones
    async def add_clone(self, bot_id, token, username, owner):
        await self.meta.clones.update_one(
            {"_id": bot_id}, {"$set": {"token": token, "username": username, "owner": owner, "ts": time.time()}}, upsert=True
        )

    async def del_clone(self, bot_id):
        return (await self.meta.clones.delete_one({"_id": bot_id})).deleted_count > 0

    async def list_clones(self, owner=None):
        q = {"owner": owner} if owner else {}
        return [d async for d in self.meta.clones.find(q)]

    # ------------------------------------------------------------------ verification tokens
    async def save_token(self, token, uid, payload="", short=True):
        await self.meta.verify.insert_one({"_id": token, "uid": uid, "ts": time.time(), "payload": payload, "short": short})

    async def pop_token(self, token):
        return await self.meta.verify.find_one_and_delete({"_id": token})

    # ------------------------------------------------------------------ scheduled deletes
    async def schedule_delete(self, bot_id, chat_id, msg_id, when):
        await self.meta.deletes.insert_one({"bot": bot_id, "chat": chat_id, "msg": msg_id, "when": when})

    async def due_deletes(self, limit=200):
        return await self.meta.deletes.find({"when": {"$lte": time.time()}}).limit(limit).to_list(limit)

    async def remove_deletes(self, ids):
        if ids:
            await self.meta.deletes.delete_many({"_id": {"$in": ids}})

    # ------------------------------------------------------------------ files
    async def _size_mb(self, i):
        ts, val = self._size_cache.get(i, (0, 0))
        if time.time() - ts < 60:
            return val
        try:
            st = await self.file_dbs[i].command("dbstats")
            val = (st.get("storageSize", 0) + st.get("indexSize", 0)) / 1048576
        except Exception as e:
            log.warning("dbstats failed on db %d: %s", i, e)
        self._size_cache[i] = (time.time(), val)
        return val

    async def active_db(self):
        if not self.on("multi_db") or len(self.file_dbs) == 1:
            return 0
        for i in range(len(self.file_dbs)):
            if i in self._full:
                continue
            if await self._size_mb(i) < Config.DB_SIZE_LIMIT_MB:
                return i
        return len(self.file_dbs) - 1

    async def save_files(self, docs):
        """Returns (inserted, duplicates, errors)."""
        if not docs:
            return 0, 0, 0
        idx = await self.active_db()
        ids = [d["_id"] for d in docs]
        existing = set()
        for i, d in enumerate(self.file_dbs):
            if i != idx:
                existing.update([x["_id"] async for x in d.files.find({"_id": {"$in": ids}}, {"_id": 1})])
        fresh = [d for d in docs if d["_id"] not in existing]
        dup, ins, errs = len(docs) - len(fresh), 0, 0
        if fresh:
            try:
                ins = len((await self.file_dbs[idx].files.insert_many(fresh, ordered=False)).inserted_ids)
            except BulkWriteError as e:
                det = e.details or {}
                ins = det.get("nInserted", 0)
                for w in det.get("writeErrors", []):
                    if w.get("code") == 11000:
                        dup += 1
                    else:
                        errs += 1
                        if "quota" in str(w.get("errmsg", "")).lower() or w.get("code") == 8000:
                            self._full.add(idx)
                            log.error("database %d is full", idx)
        return ins, dup, errs

    async def get_file(self, uid):
        for d in self.file_dbs:
            doc = await d.files.find_one({"_id": uid})
            if doc:
                return doc
        return None

    async def set_bin_id(self, uid, bin_id):
        await asyncio.gather(*[d.files.update_one({"_id": uid}, {"$set": {"bin_id": bin_id}}) for d in self.file_dbs])

    async def search(self, words, flt, limit=None):
        limit = limit or Config.MAX_RESULTS
        if not words and not flt:
            return []
        q = build_query(words, flt)

        async def one(d):
            return await d.files.find(q, LITE).limit(limit).to_list(limit)

        parts = await asyncio.gather(*[one(d) for d in self.file_dbs])
        return [x for p in parts for x in p][:limit]

    async def count_query(self, words, flt):
        q = build_query(words, flt)
        return sum(await asyncio.gather(*[d.files.count_documents(q) for d in self.file_dbs]))

    async def delete_query(self, words, flt):
        q = build_query(words, flt)
        rs = await asyncio.gather(*[d.files.delete_many(q) for d in self.file_dbs])
        return sum(r.deleted_count for r in rs)

    async def delete_ids(self, uids):
        rs = await asyncio.gather(*[d.files.delete_many({"_id": {"$in": list(uids)}}) for d in self.file_dbs])
        return sum(r.deleted_count for r in rs)

    async def delete_channel(self, chat_id):
        rs = await asyncio.gather(*[d.files.delete_many({"chat_id": chat_id}) for d in self.file_dbs])
        return sum(r.deleted_count for r in rs)

    async def delete_all(self):
        rs = await asyncio.gather(*[d.files.delete_many({}) for d in self.file_dbs])
        return sum(r.deleted_count for r in rs)

    async def count_files(self):
        return sum(await asyncio.gather(*[d.files.estimated_document_count() for d in self.file_dbs]))

    async def all_titles(self):
        """{normalised_title: display_title} over every database (for spell check)."""
        out = {}

        async def one(d):
            pipe = [
                {"$match": {"title_key": {"$ne": ""}}},
                {"$group": {"_id": "$title_key", "t": {"$first": "$title"}}},
            ]
            async for r in d.files.aggregate(pipe, allowDiskUse=True):
                out.setdefault(r["_id"], r["t"])

        await asyncio.gather(*[one(d) for d in self.file_dbs])
        return out

    async def serial_counts(self):
        """{title_key: (display_title, file_count)} over every database, with clip/promo titles folded
        into the real serial (read-time only - nothing is rewritten in the database)."""
        raw = {}

        async def one(d):
            pipe = [
                {"$match": {"title_key": {"$ne": ""}}},
                {"$group": {"_id": "$title_key", "t": {"$first": "$title"}, "f": {"$first": "$file_name"}, "n": {"$sum": 1}}},
            ]
            async for r in d.files.aggregate(pipe, allowDiskUse=True):
                t, n, f = raw.get(r["_id"], (r["t"], 0, r.get("f") or ""))
                raw[r["_id"]] = (t, n + r["n"], f)

        await asyncio.gather(*[one(d) for d in self.file_dbs])
        out, self._ser_members = fold_titles(raw, Config.SERIAL_MERGE_MIN)
        return out

    def _members(self, keys):
        m = getattr(self, "_ser_members", {})
        return list(dict.fromkeys(x for k in keys for x in m.get(k, [k])))

    async def delete_titles(self, keys):
        """Permanently delete every indexed file of these serials (and of the clip titles folded into them)."""
        ks = self._members(keys)
        res = await asyncio.gather(*[d.files.delete_many({"title_key": {"$in": ks}}) for d in self.file_dbs])
        self._ser_ts = 0
        return sum(r.deleted_count for r in res)

    async def merge_titles(self, keys, target):
        """Give all files of these titles one serial name. The new name's words are ADDED to each file's
        search tokens (old tokens stay), so the files are found by the new name and the old name."""
        ks = self._members(keys)
        new_words = list(dict.fromkeys(words(target)))
        tk = " ".join(new_words)
        upd = {"$set": {"title": target, "title_key": tk}}
        if new_words:
            upd["$addToSet"] = {"tokens": {"$each": new_words}}
        res = await asyncio.gather(*[d.files.update_many({"title_key": {"$in": ks}}, upd) for d in self.file_dbs])
        self._ser_ts = 0
        return sum(r.modified_count for r in res)

    async def serial_status(self):
        """[(title_key, title, files, has_poster)] sorted by title. File counts are cached for 5 minutes."""
        if time.time() - getattr(self, "_ser_ts", 0) > 300:
            self._ser_counts = await self.serial_counts()
            self._ser_ts = time.time()
        rows = [(k, t, n, bool(self.poster_for(k))) for k, (t, n) in self._ser_counts.items()]
        rows.sort(key=lambda r: (r[1] or "").lower())
        return rows

    async def episode_rows(self, title_key=None):
        """Distinct (title, season, quality, episode) over every database + count of files without an episode."""
        rows, noep = {}, {}
        base = {"title_key": {"$ne": ""}}
        if title_key:
            base["title_key"] = {"$regex": re.escape(title_key)}

        async def one(d):
            pipe = [
                {"$match": {**base, "episode": {"$ne": None, "$exists": True}}},
                {"$group": {"_id": {"k": "$title_key", "s": "$season", "q": "$quality", "e": "$episode"}, "t": {"$first": "$title"}}},
            ]
            async for r in d.files.aggregate(pipe, allowDiskUse=True):
                i = r["_id"]
                rows[(i["k"], i.get("s"), i.get("q"), i["e"])] = {**i, "t": r["t"]}
            pipe2 = [
                {"$match": {**base, "$or": [{"episode": None}, {"episode": {"$exists": False}}]}},
                {"$group": {"_id": "$title_key", "n": {"$sum": 1}}},
            ]
            async for r in d.files.aggregate(pipe2, allowDiskUse=True):
                noep[r["_id"]] = noep.get(r["_id"], 0) + r["n"]

        await asyncio.gather(*[one(d) for d in self.file_dbs])
        return list(rows.values()), noep

    async def stats(self):
        users, chats, files = await asyncio.gather(
            self.meta.users.estimated_document_count(),
            self.meta.chats.estimated_document_count(),
            self.count_files(),
        )
        per = []
        for i, d in enumerate(self.file_dbs):
            per.append((i + 1, await d.files.estimated_document_count(), await self._size_mb(i)))
        premium = await self.meta.users.count_documents({"premium_until": {"$gt": time.time()}})
        return {
            "users": users, "chats": chats, "files": files, "per_db": per, "premium": premium,
            "banned_users": len(self.banned_users), "banned_chats": len(self.banned_chats),
            "channels": len(self.channels),
            "clones": await self.meta.clones.estimated_document_count(),
        }
