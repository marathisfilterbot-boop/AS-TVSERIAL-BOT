"""/rename — reply to a file with the new name. Uses the user's caption and thumbnail."""
import asyncio
import logging
import os
import re
import shutil
import uuid

from pyrogram import Client, filters

from config import Config
from core import db, make_caption, not_banned
from utils import humanbytes, parse_filename

log = logging.getLogger("rename")
_sem = asyncio.Semaphore(Config.MAX_CONCURRENT_RENAMES)
BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


@Client.on_message(filters.command("rename") & not_banned)
async def rename(client, m):
    if not db.on("rename"):
        return await m.reply("✏️ File renaming is currently disabled.")
    r = m.reply_to_message
    media = r and (r.document or r.video or r.audio)
    if not media or len(m.command) < 2:
        return await m.reply("Reply to a file with <code>/rename New Name.mkv</code>")
    new = BAD.sub("", m.text.split(None, 1)[1]).strip()[:200]
    if not new:
        return await m.reply("❌ Invalid file name.")
    old = getattr(media, "file_name", "") or ""
    old_ext = os.path.splitext(old)[1]
    if not os.path.splitext(new)[1] and old_ext:
        new += old_ext
    if (media.file_size or 0) > Config.MAX_RENAME_SIZE_MB * 1048576:
        return await m.reply(f"❌ Files above {Config.MAX_RENAME_SIZE_MB} MB cannot be renamed here.")

    status = await m.reply("⏳ Waiting in queue…" if _sem.locked() else "⬇️ Downloading…")
    folder = os.path.join("downloads", uuid.uuid4().hex)
    thumb_path = None
    async with _sem:
        try:
            await status.edit_text("⬇️ Downloading…")
            path = await client.download_media(r, file_name=os.path.join(folder, new))
            if not path:
                return await status.edit_text("❌ Download failed.")
            u = await db.get_user(m.from_user.id)
            thumb = u.get("thumb")
            if not thumb and db.on("poster"):  # no personal thumbnail: use the serial's poster
                pid = db.poster_for(parse_filename(new)["title_key"])
                pdoc = await db.get_poster(pid) if pid else None
                thumb = pdoc.get("thumb") if pdoc else None
            if thumb:
                thumb_path = os.path.join(folder, "thumb.jpg")
                with open(thumb_path, "wb") as f:
                    f.write(bytes(thumb))
            doc = {
                "file_name": new, "file_size": os.path.getsize(path),
                "title": os.path.splitext(new)[0],
            }
            await status.edit_text("⬆️ Uploading…")
            await client.send_document(
                m.chat.id, path, file_name=new, thumb=thumb_path,
                caption=make_caption(doc, u), force_document=True,
            )
            await status.delete()
        except Exception as e:
            log.exception("rename failed")
            await status.edit_text(f"❌ Rename failed: <code>{type(e).__name__}</code>")
        finally:
            shutil.rmtree(folder, ignore_errors=True)
