"""Per-user caption and thumbnail settings."""
import io

from pyrogram import Client, filters

from core import db, not_banned
from utils import esc

PLACEHOLDERS = "{file_name} {file_size} {title} {season} {episode} {quality} {year} {language} {air_date}"


def make_thumb(raw: bytes) -> bytes:
    """Telegram thumbnails: JPEG, max 320px, < 200 KB."""
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((320, 320))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return raw


@Client.on_message(filters.command("setcaption") & not_banned)
async def set_caption(client, m):
    if m.reply_to_message and (m.reply_to_message.text or m.reply_to_message.caption):
        r = m.reply_to_message
        text = (r.text or r.caption).html
    elif len(m.command) > 1:
        text = m.text.html.split(None, 1)[1]
    else:
        return await m.reply(
            "Usage: <code>/setcaption your caption</code> (or reply to a text)\n\n"
            f"Placeholders:\n<code>{esc(PLACEHOLDERS)}</code>\n\n"
            "Example: <code>&lt;b&gt;{file_name}&lt;/b&gt; | {file_size}</code>"
        )
    await db.set_user(m.from_user.id, caption=text[:900])
    await m.reply("✅ Caption saved. It is used for every file I send you and for /rename.")


@Client.on_message(filters.command("delcaption") & not_banned)
async def del_caption(client, m):
    await db.unset_user(m.from_user.id, "caption")
    await m.reply("✅ Caption removed — the default caption will be used.")


@Client.on_message(filters.command("viewcaption") & not_banned)
async def view_caption(client, m):
    u = await db.get_user(m.from_user.id)
    if not u.get("caption"):
        return await m.reply("You have no custom caption. Use /setcaption.")
    await m.reply("Your caption:\n\n" + u["caption"])


@Client.on_message(filters.command("setthumb") & not_banned)
async def set_thumb(client, m):
    r = m.reply_to_message
    if not (r and r.photo):
        return await m.reply("Reply to a <b>photo</b> with /setthumb.")
    buf = await client.download_media(r.photo, in_memory=True)
    await db.set_user(m.from_user.id, thumb=make_thumb(bytes(buf.getbuffer())))
    await m.reply("✅ Thumbnail saved. It is used on files you /rename.")


@Client.on_message(filters.command("delthumb") & not_banned)
async def del_thumb(client, m):
    await db.unset_user(m.from_user.id, "thumb")
    await m.reply("✅ Thumbnail removed.")


@Client.on_message(filters.command("viewthumb") & not_banned)
async def view_thumb(client, m):
    u = await db.get_user(m.from_user.id)
    if not u.get("thumb"):
        return await m.reply("You have no thumbnail. Reply to a photo with /setthumb.")
    f = io.BytesIO(bytes(u["thumb"]))
    f.name = "thumb.jpg"
    await m.reply_photo(f, caption="Your thumbnail")
