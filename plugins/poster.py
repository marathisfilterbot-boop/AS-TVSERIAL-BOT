"""Admin: set a poster once per serial name. It is used for every episode of that serial automatically."""
import asyncio
import io
from urllib.parse import quote

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from config import Config
from core import admin_only, db, main_bot
from utils import esc, make_poster, norm_key, sign, words

ADM = admin_only & main_bot
USAGE = (
    "🖼 <b>Serial poster</b>\n"
    "Send a photo with the caption (or reply to a photo with):\n"
    "<code>/setposter Anupamaa</code>\n\n"
    "• Other spellings of the same serial: <code>/setposter Anupamaa, Anupama</code>\n"
    "• Optional info text under the poster: <code>/setposter Anupamaa | ⭐ 8.0/10 • Drama • Hindi</code>\n"
    "• Or write the info on the lines below the name (name must be on the first line). "
    "Bold, italic, quote, spoiler and links are kept.\n\n"
    "One poster covers every episode and season of that serial.\n"
    "/posters — list · /delposter name — remove"
)


@Client.on_message(filters.command("setposter") & ADM)
async def set_poster(client, m):
    text = m.text or m.caption or ""
    parts = text.split(None, 1)
    r = m.reply_to_message
    photo = m.photo or (r.photo if r else None)
    if len(parts) < 2 or not photo:
        return await m.reply(USAGE)
    first, _, rest = parts[1].partition("\n")  # first line = name(s); lines below it = info text
    names_part, _, info_plain = first.partition("|")
    info_plain = "\n".join(x for x in (info_plain.strip(), rest.strip()) if x)
    names = [n.strip() for n in names_part.split(",") if norm_key(n)]
    if not names:
        return await m.reply(USAGE)
    keys = list(dict.fromkeys(norm_key(n) for n in names))
    # keep the formatting (bold, italic, quote, spoiler, links...) of the info text
    src = m.caption or m.text
    info = ""
    hp = (src.html if src else "").split(None, 1)
    if len(hp) > 1:
        first_h, _, rest_h = hp[1].partition("\n")
        info = "\n".join(x for x in (first_h.partition("|")[2].strip(), rest_h.strip()) if x)
    if not info and info_plain:
        info = esc(info_plain)
    if not info and r and r.caption:
        info = r.caption.html
        info_plain = r.caption
    if len(info_plain) > 700:
        return await m.reply("❌ Info text is too long (max 700 characters).")
    buf = await client.download_media(photo, in_memory=True)
    big, small = await asyncio.to_thread(make_poster, bytes(buf.getbuffer()))
    await db.set_poster(keys, names[0], big, small, info)
    n = await db.count_query(words(names[0]), {})
    msg = f"✅ Poster saved for <b>{esc(names[0])}</b>."
    if n:
        msg += f"\n{n} indexed file(s) match this name — they all use this poster now."
    else:
        msg += "\n⚠️ No indexed file matches this name yet. Check the spelling against the file names."
    await m.reply(msg)


@Client.on_message(filters.command("delposter") & ADM)
async def del_poster(client, m):
    if len(m.command) < 2:
        return await m.reply("Usage: <code>/delposter Anupamaa</code>")
    key = norm_key(m.text.split(None, 1)[1])
    await m.reply("✅ Poster removed." if await db.del_poster(key) else "No poster with that name. See /posters")


@Client.on_message(filters.command("posters") & ADM)
async def list_posters(client, m):
    rows = await db.list_posters()
    if not rows:
        return await m.reply("No posters yet.\n\n" + USAGE)
    rows.sort(key=lambda r: r.get("title", "").lower())
    text = f"🖼 <b>{len(rows)} poster(s)</b>\n" + "\n".join(
        f"• {esc(r.get('title', ''))}" + (f" <i>({esc(', '.join(r['keys'][1:]))})</i>" if len(r.get("keys", [])) > 1 else "")
        for r in rows[:100]
    )
    if len(rows) > 100:
        text += f"\n…and {len(rows) - 100} more"
    await m.reply(text)


@Client.on_message(filters.command("serials") & ADM)
async def serials(client, m):
    """All added serials (most files first) and whether each has a poster. /serials [noposter|poster] [min files] [name]"""
    args = m.command[1:]
    mode = "all"
    if args and args[0].lower() in ("noposter", "no", "missing"):
        mode, args = "no", args[1:]
    elif args and args[0].lower() in ("poster", "yes"):
        mode, args = "yes", args[1:]
    nums = [a for a in args if a.isdigit()]  # a number = minimum files, e.g. /serials noposter 20
    args = [a for a in args if not a.isdigit()]
    min_files = int(nums[0]) if nums else 0
    q = norm_key(" ".join(args))
    rows = await db.serial_status()
    if not rows:
        return await m.reply("No serials indexed yet.")
    total, with_p = len(rows), sum(1 for r in rows if r[3])
    shown = [r for r in rows if (not q or q in r[0]) and r[2] >= min_files and (mode == "all" or (mode == "yes") == r[3])]
    shown.sort(key=lambda r: (-r[2], (r[1] or "").lower()))  # most files first
    head = f"🖼 Serials: {total} · ✅ poster: {with_p} · ❌ no poster: {total - with_p}"
    if mode != "all" or q or min_files:
        head += f"\nShowing {len(shown)}" + (f" (min {min_files} files)" if min_files else "")
    lines = [f"{'✅' if r[3] else '❌'} {r[1]} ({r[2]} files)" for r in shown]
    markup = None
    if Config.URL.startswith("http"):
        link = f"{Config.URL}/serials?t={sign('serials')}"
        markup = Markup([[Btn("🌐 Online पहा", url=link)]])
    text = head + "\n\n" + "\n".join(lines)
    if len(esc(text)) <= 3800:
        await m.reply(esc(text), reply_markup=markup)
    else:
        f = io.BytesIO(text.encode())
        f.name = "serials.txt"
        await m.reply_document(f, caption=head[:1000], reply_markup=markup)
