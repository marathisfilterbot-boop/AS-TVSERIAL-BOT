"""Tiny web server: health check + stream/download of files stored in BIN_CHANNEL (HTTP Range supported)."""
import hmac
import html
import logging
import re
from urllib.parse import quote

from aiohttp import web

from datetime import datetime, timedelta, timezone

from config import Config
from core import db, state
from utils import TTLDict, humanbytes, missing_report, norm_key, sign

log = logging.getLogger("web")
CHUNK = 1024 * 1024  # pyrogram stream_media chunk size
_msgs = TTLDict(900, 500)
_miss_cache = TTLDict(300, 50)  # /missing page: (query) -> (blocks, totals)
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


# --------------------------------------------------------------------------- /missing online page (admin link only)
MISSING_HTML = """<!doctype html><html lang="mr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Missing Episodes</title>
<style>
body{margin:0;background:#0f1115;color:#e8e8e8;font-family:system-ui,sans-serif;padding:14px;max-width:900px;margin:auto}
h1{font-size:1.3rem;margin:6px 0}.sub{color:#9aa;font-size:.85rem;margin-bottom:12px}
input[type=text],textarea{width:100%;box-sizing:border-box;background:#171a21;color:#e8e8e8;border:1px solid #333;border-radius:10px;padding:10px;font-size:1rem}
textarea{height:110px;margin-top:6px}button{background:#2b7cff;color:#fff;border:0;border-radius:8px;padding:9px 16px;font-size:.95rem;margin-top:6px}
label{display:inline-block;margin:8px 0;font-size:.95rem}
details{background:#171a21;border-radius:10px;margin:8px 0;padding:8px 12px}summary{cursor:pointer;font-weight:600;word-break:break-word}
pre{white-space:pre-wrap;word-break:break-word;margin:8px 0 2px;font-family:inherit;font-size:.9rem;line-height:1.5;color:#cfd3da}
.box{background:#171a21;border-radius:10px;padding:10px 12px;margin:12px 0}.ok{color:#5fd38a}.no{color:#ff6b6b}
</style></head><body>
<h1>📊 Missing Episodes</h1>
<div class="sub">सिरियल्स: <b>__TITLES__</b> · seasons: <b>__SEASONS__</b> · missing slots: <b>__GAPS__</b> · अपडेट: __TIME__<br>(प्रत्येक season मध्ये सापडलेला पहिला ते शेवटचा episode हीच range धरली आहे)</div>
<div class="box"><b>✅ काय add केले / ❌ काय नाही — यादी तपासा</b><br>
<textarea id="list" placeholder="प्रत्येक ओळीत एक सिरियलचे नाव लिहा"></textarea>
<button onclick="check()">तपासा</button><div id="out"></div></div>
<input type="text" id="q" placeholder="सिरियल शोधा..." oninput="apply()">
<label><input type="checkbox" id="only" onchange="apply()"> फक्त missing असलेले</label> · दिसत आहेत: <b id="cnt">0</b>
<div id="cards">__CARDS__</div>
<script>
const norm=s=>s.toLowerCase().replace(/[^\\p{L}\\p{N}]+/gu,'');
const cards=[...document.querySelectorAll('details')];
const keys=cards.map(c=>norm(c.dataset.name));
function apply(){const q=norm(document.getElementById('q').value),only=document.getElementById('only').checked;let n=0;
cards.forEach(c=>{const ok=(!q||norm(c.dataset.name).includes(q))&&(!only||c.dataset.bad==='1');c.style.display=ok?'':'none';if(ok)n++});
document.getElementById('cnt').textContent=n}
function check(){const out=document.getElementById('out');out.textContent='';
const lines=document.getElementById('list').value.split('\\n').map(s=>s.trim()).filter(Boolean);
lines.forEach(l=>{const k=norm(l);if(!k)return;const hit=keys.some(n=>n.includes(k));
const d=document.createElement('div');d.className=hit?'ok':'no';d.textContent=(hit?'✅ ':'❌ ')+l;out.appendChild(d)})}
apply();
</script></body></html>"""


def build_missing_page(blocks, tot):
    cards = []
    for b in blocks:
        head, _, body = b.partition("\n")
        name = head.replace("\U0001F4FA", "").split("\u2014")[0].strip()
        bad = "1" if ("\u274C" in b or "only missing here" in b) else "0"
        cards.append(
            f'<details data-name="{html.escape(name, quote=True)}" data-bad="{bad}"{" open" if bad == "1" else ""}>'
            f"<summary>{html.escape(head)}</summary><pre>{html.escape(body)}</pre></details>"
        )
    ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d-%m-%Y %I:%M %p")
    return (MISSING_HTML.replace("__TITLES__", str(tot["titles"])).replace("__SEASONS__", str(tot["seasons"]))
            .replace("__GAPS__", str(tot["gaps"])).replace("__TIME__", ist).replace("__CARDS__", "".join(cards)))


@routes.get("/missing")
async def missing_page(request):
    if not hmac.compare_digest(sign("missing").encode(), request.query.get("t", "").encode()):
        raise web.HTTPForbidden(text="Invalid link")
    q = norm_key(request.query.get("q", ""))
    data = _miss_cache.get(q)
    if not data:
        rows, noep = await db.episode_rows(q or None)
        data = _miss_cache[q] = missing_report(rows, noep)
    blocks, tot = data
    return web.Response(text=build_missing_page(blocks, tot), content_type="text/html")


# --------------------------------------------------------------------------- /serials online page (admin link only)
SERIALS_HTML = """<!doctype html><html lang="mr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Serials</title>
<style>
body{margin:0;background:#0f1115;color:#e8e8e8;font-family:system-ui,sans-serif;padding:14px;max-width:900px;margin:auto}
h1{font-size:1.3rem;margin:6px 0}.sub{color:#9aa;font-size:.9rem;margin-bottom:12px}
input[type=text]{width:100%;box-sizing:border-box;background:#171a21;color:#e8e8e8;border:1px solid #333;border-radius:10px;padding:10px;font-size:1rem}
label{display:inline-block;margin:8px 0;font-size:.95rem}
ul{list-style:none;padding:0;margin:8px 0}li{background:#171a21;border-radius:10px;margin:6px 0;padding:9px 12px;word-break:break-word}
.n{color:#9aa;font-size:.85rem}
.row{display:flex;gap:8px;margin-top:8px}.row select,.row input{flex:1;min-width:0;background:#171a21;color:#e8e8e8;border:1px solid #333;border-radius:10px;padding:10px;font-size:1rem}
</style></head><body>
<h1>🖼 Serials</h1>
<div class="sub">एकूण: <b>__TOTAL__</b> · ✅ poster आहे: <b>__YES__</b> · ❌ poster नाही: <b>__NO__</b> · अपडेट: __TIME__</div>
<input type="text" id="q" placeholder="सिरियल शोधा..." oninput="apply()">
<div class="row">
<select id="sort" onchange="apply()"><option value="desc">फाईल्स: जास्त → कमी</option><option value="asc">फाईल्स: कमी → जास्त</option><option value="az">नाव: A → Z</option></select>
<input type="number" id="min" min="0" placeholder="किमान फाईल्स" oninput="apply()">
</div>
<label><input type="checkbox" id="only" onchange="apply()"> फक्त poster नसलेले</label> · दिसत आहेत: <b id="cnt">0</b>
<ul id="list">__ROWS__</ul>
<script>
const norm=s=>s.toLowerCase().replace(/[^\\p{L}\\p{N}]+/gu,'');
const ul=document.getElementById('list');
const items=[...document.querySelectorAll('li')];
function apply(){const q=norm(document.getElementById('q').value),only=document.getElementById('only').checked;
const min=parseInt(document.getElementById('min').value)||0,sort=document.getElementById('sort').value;
[...items].sort((a,b)=>sort==='az'?a.dataset.name.localeCompare(b.dataset.name):sort==='asc'?a.dataset.n-b.dataset.n:b.dataset.n-a.dataset.n).forEach(li=>ul.appendChild(li));
let n=0;items.forEach(li=>{const ok=(!q||norm(li.dataset.name).includes(q))&&(!only||li.dataset.p==='0')&&(+li.dataset.n>=min);li.style.display=ok?'':'none';if(ok)n++});
document.getElementById('cnt').textContent=n}
apply();
</script></body></html>"""


def build_serials_page(rows):
    yes = sum(1 for r in rows if r[3])
    rows = sorted(rows, key=lambda r: (-r[2], (r[1] or "").lower()))  # most files first
    items = "".join(
        f'<li data-name="{html.escape(r[1] or "", quote=True)}" data-n="{r[2]}" data-p="{1 if r[3] else 0}">'
        f'{"✅" if r[3] else "❌"} {html.escape(r[1] or "")} <span class="n">({r[2]} files)</span></li>'
        for r in rows
    )
    ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d-%m-%Y %I:%M %p")
    return (SERIALS_HTML.replace("__TOTAL__", str(len(rows))).replace("__YES__", str(yes))
            .replace("__NO__", str(len(rows) - yes)).replace("__TIME__", ist).replace("__ROWS__", items))


@routes.get("/serials")
async def serials_page(request):
    if not hmac.compare_digest(sign("serials").encode(), request.query.get("t", "").encode()):
        raise web.HTTPForbidden(text="Invalid link")
    return web.Response(text=build_serials_page(await db.serial_status()), content_type="text/html")


def make_app():
    app = web.Application()
    app.add_routes(routes)
    return app
