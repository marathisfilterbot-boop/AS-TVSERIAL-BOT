"""Tiny web server: health check + stream/download of files stored in BIN_CHANNEL (HTTP Range supported)."""
import hmac
import html
import logging
import re
from urllib.parse import quote

from aiohttp import web

from config import Config
from core import state
from utils import TTLDict, humanbytes, sign

log = logging.getLogger("web")
CHUNK = 1024 * 1024  # pyrogram stream_media chunk size
_msgs = TTLDict(900, 500)
routes = web.RouteTableDef()


@routes.get("/")
async def index(_):
    return web.Response(text="TV Serial AutoFilter Bot is running ✅")


@routes.get("/health")
async def health(_):
    return web.json_response({"ok": True})


async def _load(request):
    try:
        mid = int(request.match_info["id"])
    except ValueError:
        raise web.HTTPNotFound()
    if not hmac.compare_digest(sign(mid), request.match_info["hash"]):
        raise web.HTTPForbidden(text="Invalid link")
    client = state["main"]
    if not (client and Config.BIN_CHANNEL):
        raise web.HTTPServiceUnavailable()
    msg = _msgs.get(mid)
    if not msg:
        try:
            msg = await client.get_messages(Config.BIN_CHANNEL, mid)
        except Exception:
            raise web.HTTPNotFound()
        _msgs[mid] = msg
    media = msg.document or msg.video or msg.audio or msg.animation
    if not media:
        raise web.HTTPNotFound()
    return client, msg, media


@routes.get("/watch/{id}/{hash}")
async def watch(request):
    _c, _m, media = await _load(request)
    name = media.file_name or "video"
    src = f"/dl/{request.match_info['id']}/{request.match_info['hash']}?inline=1"
    tag = "audio" if (media.mime_type or "").startswith("audio") else "video"
    page = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(name)}</title>
<style>body{{margin:0;background:#0f1115;color:#e8e8e8;font-family:system-ui,sans-serif;text-align:center}}
{tag}{{width:100%;max-height:80vh;background:#000}}h1{{font-size:1rem;padding:12px;word-break:break-word}}
a{{display:inline-block;margin:12px;padding:10px 18px;background:#2b7cff;color:#fff;border-radius:8px;text-decoration:none}}</style></head>
<body><h1>{html.escape(name)} · {humanbytes(media.file_size)}</h1>
<{tag} src="{src}" controls autoplay playsinline></{tag}><br>
<a href="{src.replace('?inline=1', '')}">⬇️ Download</a></body></html>"""
    return web.Response(text=page, content_type="text/html")


@routes.get("/dl/{id}/{hash}")
async def download(request):
    client, msg, media = await _load(request)
    size = media.file_size
    name = media.file_name or f"file_{msg.id}"
    mime = media.mime_type or "application/octet-stream"
    start, end, status = 0, size - 1, 200
    rng = request.headers.get("Range")
    if rng:
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(size - int(m.group(2)), 0)
            end = min(end, size - 1)
            if start > end or start >= size:
                return web.Response(status=416, headers={"Content-Range": f"bytes */{size}"})
            status = 206
    disp = "inline" if request.query.get("inline") else "attachment"
    headers = {
        "Content-Type": mime,
        "Content-Length": str(end - start + 1),
        "Accept-Ranges": "bytes",
        "Content-Disposition": f"{disp}; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "no-store",
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    resp = web.StreamResponse(status=status, headers=headers)
    await resp.prepare(request)
    if request.method == "HEAD":
        return resp
    skip, remaining = start % CHUNK, end - start + 1
    try:
        async for chunk in client.stream_media(msg, offset=start // CHUNK):
            if skip:
                chunk, skip = chunk[skip:], 0
            chunk = chunk[:remaining]
            await resp.write(chunk)
            remaining -= len(chunk)
            if remaining <= 0:
                break
    except (ConnectionResetError, ConnectionError):
        pass  # viewer closed the player
    except Exception as e:
        log.warning("stream error: %s", e)
    return resp


def make_app():
    app = web.Application()
    app.add_routes(routes)
    return app
