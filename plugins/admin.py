"""Admin commands: stats, logs, broadcast, users/chats lists, bans, force-sub channels, restart."""
import asyncio
import io
import json
import logging
import os
import sys
import time

from pyrogram import Client, filters
from pyrogram.errors import FloodWait, InputUserDeactivated, PeerIdInvalid, UserIsBlocked

import core
from config import FEATURES, Config
from core import admin_only, db, main_bot, state
from utils import esc, human_time, missing_report, norm_key

log = logging.getLogger("admin")
ADM = admin_only & main_bot


@Client.on_message(filters.command("stats") & ADM)
async def stats(client, m):
    s = await db.stats()
    dbs = "\n".join(f"  DB{i}: {n:,} files · {mb:.0f} MB" for i, n, mb in s["per_db"])
    on = ", ".join(label for k, label, _d in FEATURES if db.on(k)) or "none"
    await m.reply(
        "📊 <b>Bot statistics</b>\n"
        f"👤 Users: <b>{s['users']:,}</b>\n💬 Chats: <b>{s['chats']:,}</b>\n"
        f"📁 Indexed files: <b>{s['files']:,}</b>\n{dbs}\n"
        f"📡 Channels: {s['channels']}\n💎 Premium users: {s['premium']}\n"
        f"🚫 Banned users/chats: {s['banned_users']}/{s['banned_chats']}\n🧬 Clones: {s['clones']}\n"
        f"⏱ Uptime: {human_time(time.time() - state['started'])}\n\n"
        f"⚙️ <b>Enabled:</b> {on}"
    )


@Client.on_message(filters.command("logs") & ADM)
async def logs(client, m):
    if os.path.exists("bot.log") and os.path.getsize("bot.log"):
        await m.reply_document("bot.log", caption="📄 bot.log")
    else:
        await m.reply("No log file yet.")


@Client.on_message(filters.command("users") & ADM)
async def users(client, m):
    rows = await db.user_rows()
    now = time.time()
    lines = [f"{r['_id']} | {r.get('name', '')} | {'premium' if r.get('premium_until', 0) > now else 'free'}" for r in rows]
    f = io.BytesIO(("\n".join(lines) or "empty").encode())
    f.name = "users.txt"
    await m.reply_document(f, caption=f"👤 {len(rows):,} users")


@Client.on_message(filters.command("chats") & ADM)
async def chats(client, m):
    rows = await db.chat_rows()
    lines = [f"{r['_id']} | {r.get('title', '')} | {r.get('type', '')}" for r in rows]
    f = io.BytesIO(("\n".join(lines) or "empty").encode())
    f.name = "chats.txt"
    await m.reply_document(f, caption=f"💬 {len(rows):,} chats")


# --------------------------------------------------------------------------- broadcast
async def _broadcast(client, m, ids, forget):
    src = m.reply_to_message
    status = await m.reply(f"📣 Broadcasting to {len(ids):,} chats…")
    ok = blocked = fail = 0
    t0 = time.time()

    async def one(cid):
        nonlocal ok, blocked, fail
        for attempt in (1, 2):
            try:
                await src.copy(cid)
                ok += 1
                return
            except FloodWait as e:
                await asyncio.sleep(e.value + 1)
            except (UserIsBlocked, InputUserDeactivated, PeerIdInvalid):
                blocked += 1
                await forget(cid)
                return
            except Exception:
                fail += 1
                return
        fail += 1

    for i in range(0, len(ids), 20):
        await asyncio.gather(*[one(c) for c in ids[i:i + 20]])
        if (i // 20) % 10 == 0:
            try:
                await status.edit_text(f"📣 {min(i + 20, len(ids)):,}/{len(ids):,} · ✅ {ok} · 🚫 {blocked} · ❌ {fail}")
            except Exception:
                pass
        await asyncio.sleep(1)
    await status.edit_text(
        f"✅ <b>Broadcast done</b> in {human_time(time.time() - t0)}\nTotal: {len(ids):,}\nDelivered: {ok:,}\n"
        f"Blocked/removed: {blocked:,}\nFailed: {fail:,}"
    )


@Client.on_message(filters.command("broadcast") & ADM)
async def broadcast(client, m):
    if not m.reply_to_message:
        return await m.reply("Reply to the message you want to broadcast to all users.")
    await _broadcast(client, m, await db.user_ids(), db.remove_user)


@Client.on_message(filters.command("grpbroadcast") & ADM)
async def grp_broadcast(client, m):
    if not m.reply_to_message:
        return await m.reply("Reply to the message you want to send to all groups.")
    await _broadcast(client, m, await db.chat_ids(), db.remove_chat)


# --------------------------------------------------------------------------- bans
def _id_arg(m):
    if len(m.command) > 1 and m.command[1].lstrip("-").isdigit():
        return int(m.command[1]), " ".join(m.command[2:])
    return None, ""


@Client.on_message(filters.command("ban") & ADM)
async def ban(client, m):
    uid, reason = _id_arg(m)
    if uid is None:
        return await m.reply("Usage: <code>/ban user_id [reason]</code>")
    if uid in Config.ADMINS:
        return await m.reply("You cannot ban an admin.")
    await db.ban_user(uid, reason)
    await m.reply(f"🚫 Banned <code>{uid}</code>.")
    try:
        await client.send_message(uid, f"🚫 You are banned from using this bot.\nReason: {esc(reason) or 'not given'}")
    except Exception:
        pass


@Client.on_message(filters.command("unban") & ADM)
async def unban(client, m):
    uid, _ = _id_arg(m)
    if uid is None:
        return await m.reply("Usage: <code>/unban user_id</code>")
    await m.reply("✅ Unbanned." if await db.unban_user(uid) else "That user was not banned.")


@Client.on_message(filters.command("banchat") & ADM)
async def banchat(client, m):
    cid, reason = _id_arg(m)
    if cid is None:
        return await m.reply("Usage: <code>/banchat chat_id [reason]</code>")
    await db.ban_chat(cid, reason)
    try:
        await client.leave_chat(cid)
    except Exception:
        pass
    await m.reply(f"🚫 Chat <code>{cid}</code> banned and left.")


@Client.on_message(filters.command("unbanchat") & ADM)
async def unbanchat(client, m):
    cid, _ = _id_arg(m)
    if cid is None:
        return await m.reply("Usage: <code>/unbanchat chat_id</code>")
    await m.reply("✅ Chat unbanned." if await db.unban_chat(cid) else "That chat was not banned.")


# --------------------------------------------------------------------------- force-sub channels
@Client.on_message(filters.command("addfsub") & ADM)
async def addfsub(client, m):
    cid, _ = _id_arg(m)
    if cid is None:
        return await m.reply("Usage: <code>/addfsub -1001234567890</code> (bot must be admin there)")
    try:
        chat = await client.get_chat(cid)
    except Exception as e:
        return await m.reply(f"❌ Cannot access it: <code>{esc(str(e))}</code>")
    await db.add_fsub(cid)
    await m.reply(f"✅ Force-subscribe channel added: <b>{esc(chat.title or '')}</b>\nTurn the feature on in /settings.")


@Client.on_message(filters.command("delfsub") & ADM)
async def delfsub(client, m):
    cid, _ = _id_arg(m)
    if cid is None:
        return await m.reply("Usage: <code>/delfsub -1001234567890</code>")
    await db.del_fsub(cid)
    await m.reply("✅ Removed.")


@Client.on_message(filters.command("fsubs") & ADM)
async def fsubs(client, m):
    ch = await db.fsub_chats()
    await m.reply("📢 <b>Force-subscribe channels</b>\n" + ("\n".join(f"• <code>{c}</code>" for c in ch) or "none"))


# --------------------------------------------------------------------------- restart
@Client.on_message(filters.command("restart") & ADM)
async def restart(client, m):
    msg = await m.reply("♻️ Restarting…")
    with open("restart.json", "w") as f:
        json.dump({"chat": m.chat.id, "id": msg.id}, f)
    await asyncio.sleep(1)
    os.execv(sys.executable, [sys.executable] + sys.argv)


# --------------------------------------------------------------------------- missing episodes
@Client.on_message(filters.command("missing") & ADM)
async def missing(client, m):
    """/missing  -> every serial; /missing lakshmi -> only titles containing that text."""
    q = norm_key(" ".join(m.command[1:]))
    wait = await m.reply("\u23f3 Checking indexed episodes\u2026")
    rows, noep = await db.episode_rows(q or None)
    blocks, tot = missing_report(rows, noep)
    if not blocks:
        return await wait.edit("No indexed episodes with an episode number" + (f" for <b>{esc(q)}</b>." if q else "."))
    head = (f"\U0001F4CA Titles: {tot['titles']} \u00b7 Seasons: {tot['seasons']} \u00b7 "
            f"Missing episode slots: {tot['gaps']}\n(range = lowest..highest episode found for each season)")
    text = head + "\n\n" + "\n\n".join(blocks)
    if len(esc(text)) <= 3800:
        await wait.edit(esc(text))
    else:
        f = io.BytesIO(text.encode())
        f.name = "missing_episodes.txt"
        await wait.delete()
        await m.reply_document(f, caption=head)


