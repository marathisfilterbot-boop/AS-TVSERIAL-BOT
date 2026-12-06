"""Admin: connect channels, index files (1 lakh+ safe, batched), auto-index new posts, delete indexed files."""
import asyncio
import logging
import re
import secrets
import time

from pyrogram import Client, filters
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

import core
from core import admin_only, db, main_bot, pending, state
from config import Config
from utils import build_doc, esc, format_name, humanbytes, parse_query

log = logging.getLogger("index")
LINK = re.compile(r"(?:https?://)?t\.me/(c/)?([\w]+)/(\d+)")
BATCH = 200  # get_messages limit for bots


# --------------------------------------------------------------------------- "new file added" alert
_new_files = []      # files indexed during the last few seconds
_flush_task = None
NOTIFY_WAIT = 8      # seconds: many files posted together -> ONE summary message
NOTIFY_LINES = 15    # at most this many files are listed in a message


async def _flush_new_files():
    global _flush_task
    await asyncio.sleep(NOTIFY_WAIT)
    files, _new_files[:] = list(_new_files), []
    _flush_task = None
    if not files:
        return
    lines = []
    for d in files[:NOTIFY_LINES]:
        ep = f" · E{d['episode']}" if d.get("episode") is not None else ""
        lines.append(f"• <code>{esc(d.get('file_name') or '')}</code> ({humanbytes(d.get('file_size'))}){ep}")
    more = f"\n…and <b>{len(files) - NOTIFY_LINES}</b> more" if len(files) > NOTIFY_LINES else ""
    text = f"✅ <b>{len(files)} new file(s) added</b>\n" + "\n".join(lines) + more
    if Config.LOG_CHANNEL:
        await core.log_ch(text)
    else:  # no log channel -> tell the admins in PM
        for aid in Config.ADMINS:
            try:
                await state["main"].send_message(aid, text)
            except Exception as e:
                log.warning("new-file alert to %s failed: %s", aid, e)


def notify_new_file(doc):
    global _flush_task
    if not Config.INDEX_NOTIFY:
        return
    _new_files.append(doc)
    if _flush_task is None:
        _flush_task = asyncio.create_task(_flush_new_files())


def get_media(m):
    for t in ("document", "video", "audio"):
        x = getattr(m, t, None)
        if x:
            return x, t
    return None, None


# --------------------------------------------------------------------------- channels
@Client.on_message(filters.command("connect") & admin_only & main_bot)
async def connect(client, m):
    if len(m.command) < 2 or not m.command[1].lstrip("-").isdigit():
        return await m.reply("Usage: <code>/connect -1001234567890</code>\n(Add the bot to the channel as admin first.)")
    cid = int(m.command[1])
    try:
        chat = await client.get_chat(cid)
    except Exception as e:
        return await m.reply(f"❌ I cannot access that channel: <code>{esc(str(e))}</code>\nAdd me as admin first.")
    await db.add_channel(cid, chat.title or "")
    await m.reply(f"✅ Connected <b>{esc(chat.title or '')}</b>. New files posted there are indexed automatically.\nUse /index to add old files.")


@Client.on_message(filters.command("disconnect") & admin_only & main_bot)
async def disconnect(client, m):
    if len(m.command) < 2 or not m.command[1].lstrip("-").isdigit():
        return await m.reply("Usage: <code>/disconnect -1001234567890</code>")
    ok = await db.del_channel(int(m.command[1]))
    await m.reply("✅ Disconnected." if ok else "That channel was not connected.")


@Client.on_message(filters.command("channels") & admin_only & main_bot)
async def channels(client, m):
    rows = await db.list_channels()
    if not rows:
        return await m.reply("No channels connected. Use /connect.")
    await m.reply("📡 <b>Connected channels</b>\n" + "\n".join(f"• {esc(r.get('title', ''))} — <code>{r['_id']}</code>" for r in rows))


# --------------------------------------------------------------------------- auto index
async def _in_channels(_, __, m):
    return bool(m.chat) and m.chat.id in db.channels


@Client.on_message(filters.channel & (filters.document | filters.video | filters.audio) & filters.create(_in_channels) & main_bot)
async def auto_index(client, m):
    media, ftype = get_media(m)
    if media:
        doc = build_doc(m, media, ftype)
        ins, _dup, _err = await db.save_files([doc])
        if ins:
            log.info("auto-indexed %s", getattr(media, "file_name", ""))
            notify_new_file(doc)
            try:  # tell the people who follow this serial (one message per episode, sent after a short delay)
                from plugins.follow import queue_notify

                queue_notify(client, doc)
            except Exception:
                log.warning("follow alert not queued", exc_info=True)
        # rewrite the channel post caption to: @As_Official_0 / clean name-𝐴𝑁𝑆𝐻𝑈𝐿.mkv
        try:
            raw = getattr(media, "file_name", None) or (m.caption or "").strip().splitlines()[0:1] and (m.caption or "").strip().splitlines()[0]
            new_cap = format_name(raw or "")
            if raw and new_cap != (m.caption or ""):
                await m.edit_caption(esc(new_cap))
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except Exception as e:
            log.warning("caption edit failed: %s", e)


# --------------------------------------------------------------------------- manual index
async def _resolve(client, m):
    """-> (chat_id, last_id, start_id) or raises ValueError(text)."""
    args = m.command[1:]
    r = m.reply_to_message
    chat_id = last = None
    rest = args
    if r:
        fc = getattr(r, "forward_from_chat", None)
        mid = getattr(r, "forward_from_message_id", None)
        fo = getattr(r, "forward_origin", None)
        if not fc and fo:
            fc, mid = getattr(fo, "chat", None), getattr(fo, "message_id", None)
        if fc and mid:
            chat_id, last = fc.id, mid
    if chat_id is None and args:
        lm = LINK.search(args[0])
        if lm:
            chat_id = int("-100" + lm.group(2)) if lm.group(1) else (await client.get_chat(lm.group(2))).id
            last, rest = int(lm.group(3)), args[1:]
        elif len(args) >= 2 and args[0].lstrip("-").isdigit() and args[1].isdigit():
            chat_id, last, rest = int(args[0]), int(args[1]), args[2:]
    if chat_id is None:
        raise ValueError(
            "Usage:\n• Forward the <b>last</b> file of the channel here and reply to it with /index\n"
            "• <code>/index https://t.me/c/1234567890/5000</code> (link of the last message)\n"
            "• <code>/index -1001234567890 5000 [start_id]</code>"
        )
    start = int(rest[0]) if rest and rest[0].isdigit() else 1
    return chat_id, last, max(start, 1)


@Client.on_message(filters.command("index") & admin_only & main_bot)
async def index_cmd(client, m):
    if state["indexing"]:
        return await m.reply("⏳ Another indexing job is running. Cancel it first or wait.")
    try:
        chat_id, last, start = await _resolve(client, m)
        chat = await client.get_chat(chat_id)
        await client.get_messages(chat_id, last)
    except ValueError as e:
        return await m.reply(str(e))
    except Exception as e:
        return await m.reply(f"❌ Cannot read that channel: <code>{esc(str(e))}</code>\nMake sure the bot is an admin there.")
    status = await m.reply(f"⏳ Starting to index <b>{esc(chat.title or '')}</b> ({last - start + 1} message ids)…")
    await db.add_channel(chat_id, chat.title or "")
    asyncio.create_task(_run_index(client, status, chat, chat_id, start, last))


async def _run_index(client, status, chat, chat_id, start, last):
    state["indexing"], state["cancel_index"] = True, False
    total = last - start + 1
    scanned = saved = dups = errs = skipped = 0
    t0 = last_edit = time.time()
    cancel = Markup([[Btn("🛑 Cancel", callback_data="idx_cancel")]])
    try:
        for first in range(start, last + 1, BATCH):
            if state["cancel_index"]:
                break
            ids = list(range(first, min(first + BATCH, last + 1)))
            try:
                msgs = await client.get_messages(chat_id, ids)
            except FloodWait as e:
                await asyncio.sleep(e.value + 1)
                msgs = await client.get_messages(chat_id, ids)
            docs = []
            for msg in msgs:
                if not msg or msg.empty:
                    skipped += 1
                    continue
                media, ftype = get_media(msg)
                if media:
                    docs.append(build_doc(msg, media, ftype))
                else:
                    skipped += 1
            i, d, e = await db.save_files(docs)
            saved, dups, errs, scanned = saved + i, dups + d, errs + e, scanned + len(ids)
            if time.time() - last_edit > 5:
                last_edit = time.time()
                try:
                    await status.edit_text(
                        f"⏳ <b>Indexing {esc(chat.title or '')}</b>\n"
                        f"Scanned: {scanned}/{total}\nSaved: {saved}\nDuplicates: {dups}\nSkipped (no file): {skipped}\nErrors: {errs}",
                        reply_markup=cancel,
                    )
                except Exception:
                    pass
        verdict = "🛑 Cancelled" if state["cancel_index"] else "✅ Completed"
    except Exception as e:
        log.exception("indexing failed")
        verdict = f"❌ Failed: <code>{esc(str(e))}</code>"
    finally:
        state["indexing"] = False
    text = (
        f"{verdict} — <b>{esc(chat.title or '')}</b>\nScanned: {scanned}\nSaved: {saved}\nDuplicates: {dups}\n"
        f"Skipped: {skipped}\nErrors: {errs}\nTime: {int(time.time() - t0)}s"
    )
    try:
        await status.edit_text(text)
    except Exception:
        pass
    await core.log_ch("📥 " + text)
    await core.refresh_titles()


@Client.on_callback_query(filters.regex(r"^idx_cancel$") & admin_only & main_bot)
async def idx_cancel(client, cb):
    state["cancel_index"] = True
    await cb.answer("Cancelling…")


# --------------------------------------------------------------------------- delete indexed files
def _confirm(kind, text, **data):
    key = secrets.token_hex(4)
    pending[key] = {"kind": kind, **data}
    return text, Markup([[Btn("✅ Yes, delete", callback_data=f"dc#{key}"), Btn("❌ Cancel", callback_data="dx")]])


@Client.on_message(filters.command("delete") & admin_only & main_bot)
async def delete_cmd(client, m):
    r = m.reply_to_message
    if r:
        media, _ = get_media(r)
        if media:
            n = await db.delete_ids([media.file_unique_id])
            return await m.reply(f"🗑 Deleted {n} indexed file.")
    if len(m.command) < 2:
        return await m.reply(
            "Usage:\n• <code>/delete anupama s01 720p</code> — delete every match\n• reply to a file with /delete\n"
            "• /deletechannel <code>chat_id</code>\n• /deleteall"
        )
    q = m.text.split(None, 1)[1]
    words, flt = parse_query(q)
    n = await db.count_query(words, flt)
    if not n:
        return await m.reply("No indexed files match that query.")
    text, markup = _confirm("query", f"⚠️ Delete <b>{n}</b> indexed file(s) matching <code>{esc(q)}</code>?\n(Files stay in the channel; only the index entry is removed.)", words=words, flt=flt)
    await m.reply(text, reply_markup=markup)


@Client.on_message(filters.command("deletechannel") & admin_only & main_bot)
async def delete_channel(client, m):
    if len(m.command) < 2 or not m.command[1].lstrip("-").isdigit():
        return await m.reply("Usage: <code>/deletechannel -1001234567890</code>")
    text, markup = _confirm("channel", f"⚠️ Delete ALL indexed files from <code>{m.command[1]}</code>?", chat_id=int(m.command[1]))
    await m.reply(text, reply_markup=markup)


@Client.on_message(filters.command("deleteall") & admin_only & main_bot)
async def delete_all(client, m):
    text, markup = _confirm("all", "⚠️ <b>Delete the ENTIRE file index?</b> This cannot be undone.")
    await m.reply(text, reply_markup=markup)


@Client.on_callback_query(filters.regex(r"^dc#") & admin_only & main_bot)
async def delete_confirm(client, cb):
    job = pending.pop(cb.data.split("#")[1])
    if not job:
        return await cb.answer("Expired — run the command again.", show_alert=True)
    if job["kind"] == "query":
        n = await db.delete_query(job["words"], job["flt"])
    elif job["kind"] == "channel":
        n = await db.delete_channel(job["chat_id"])
    else:
        n = await db.delete_all()
    await cb.message.edit_text(f"🗑 Deleted <b>{n}</b> indexed file(s).")
    await core.log_ch(f"🗑 {cb.from_user.first_name} deleted {n} indexed file(s) ({job['kind']}).")
    await core.refresh_titles()


@Client.on_callback_query(filters.regex(r"^dx$") & admin_only & main_bot)
async def delete_cancel(client, cb):
    await cb.message.edit_text("Cancelled.")
