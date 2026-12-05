"""Tiny web server: health check + stream/download of files stored in BIN_CHANNEL (HTTP Range supported)."""
import hmac
import html
import logging
import re
from urllib.parse import quote

from aiohttp import web

from datetime import datetime, timedelta, timezone

from config import Config
from core import db, log_ch, state
from utils import TTLDict, humanbytes, missing_report, norm_key, sign, upi_link, words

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
    if not db.on("stream"):  # stream/download switched off for everyone (premium included), old links stop working too
        raise web.HTTPForbidden(text="Streaming and download links are turned off.")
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
body{margin:0;background:#0f1115;color:#e8e8e8;font-family:system-ui,sans-serif;padding:14px 14px 150px;max-width:900px;margin:auto}
h1{font-size:1.3rem;margin:6px 0}.sub{color:#9aa;font-size:.9rem;margin-bottom:12px}
input[type=text]{width:100%;box-sizing:border-box;background:#171a21;color:#e8e8e8;border:1px solid #333;border-radius:10px;padding:10px;font-size:1rem}
label{display:inline-block;margin:8px 0;font-size:.95rem}
ul{list-style:none;padding:0;margin:8px 0}li{background:#171a21;border-radius:10px;margin:6px 0;padding:9px 12px;word-break:break-word}
li input{width:20px;height:20px;vertical-align:middle;margin-right:6px}
.n{color:#9aa;font-size:.85rem}
.row{display:flex;gap:8px;margin-top:8px}.row select,.row input{flex:1;min-width:0;background:#171a21;color:#e8e8e8;border:1px solid #333;border-radius:10px;padding:10px;font-size:1rem}
.bar{position:fixed;left:0;right:0;bottom:0;background:#1b1f29;border-top:1px solid #333;padding:10px 14px;display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.bar button{background:#2b7cff;color:#fff;border:0;border-radius:8px;padding:9px 12px;font-size:.9rem}.bar .red{background:#d63b3b}
.bar input{flex:1;min-width:140px;background:#171a21;color:#e8e8e8;border:1px solid #333;border-radius:8px;padding:9px;font-size:.95rem}
</style></head><body>
<h1>🖼 Serials</h1>
<div class="sub">एकूण: <b>__TOTAL__</b> · ✅ poster आहे: <b>__YES__</b> · ❌ poster नाही: <b>__NO__</b> · अपडेट: __TIME__</div>
<input type="text" id="q" placeholder="सिरियल शोधा..." oninput="apply()">
<div class="row">
<select id="sort" onchange="apply()"><option value="desc">फाईल्स: जास्त → कमी</option><option value="asc">फाईल्स: कमी → जास्त</option><option value="az">नाव: A → Z</option></select>
<input type="number" id="min" min="0" placeholder="किमान फाईल्स" oninput="apply()">
<input type="number" id="max" min="0" placeholder="कमाल फाईल्स" oninput="apply()">
</div>
<label><input type="checkbox" id="only" onchange="apply()"> फक्त poster नसलेले</label> · दिसत आहेत: <b id="cnt">0</b>
<ul id="list">__ROWS__</ul>
<div class="bar">
<span>निवडलेले: <b id="sel">0</b> (<b id="selfiles">0</b> फाईल्स)</span>
<button onclick="selAll(true)">दिसणारे सगळे निवडा</button><button onclick="selAll(false)">निवड काढा</button>
<button class="red" onclick="act('delete')">🗑 Delete</button>
<input type="text" id="target" placeholder="खरे सिरियल नाव (merge साठी)"><button onclick="act('merge')">🔗 Merge</button>
</div>
<script>
const norm=s=>s.toLowerCase().replace(/[^\\p{L}\\p{N}]+/gu,'');
const T=new URLSearchParams(location.search).get('t')||'';
const ul=document.getElementById('list');
const items=[...document.querySelectorAll('li')];
const box=li=>li.querySelector('input');
function sel(){return items.filter(li=>box(li).checked)}
function upd(){const s=sel();document.getElementById('sel').textContent=s.length;document.getElementById('selfiles').textContent=s.reduce((a,li)=>a+(+li.dataset.n),0)}
function selAll(v){items.forEach(li=>{if(li.style.display!=='none')box(li).checked=v});upd()}
items.forEach(li=>box(li).addEventListener('change',upd));
function apply(){const q=norm(document.getElementById('q').value),only=document.getElementById('only').checked;
const min=parseInt(document.getElementById('min').value)||0,max=parseInt(document.getElementById('max').value)||0,sort=document.getElementById('sort').value;
[...items].sort((a,b)=>sort==='az'?a.dataset.name.localeCompare(b.dataset.name):sort==='asc'?a.dataset.n-b.dataset.n:b.dataset.n-a.dataset.n).forEach(li=>ul.appendChild(li));
let n=0;items.forEach(li=>{const c=+li.dataset.n;const ok=(!q||norm(li.dataset.name).includes(q))&&(!only||li.dataset.p==='0')&&c>=min&&(!max||c<=max);li.style.display=ok?'':'none';if(ok)n++});
document.getElementById('cnt').textContent=n}
async function act(a){const s=sel();if(!s.length){alert('आधी काहीतरी निवडा');return}
const target=document.getElementById('target').value.trim();
if(a==='merge'&&target.length<2){alert('खरे सिरियल नाव लिहा');return}
const files=s.reduce((x,li)=>x+(+li.dataset.n),0);
const msg=a==='delete'?'DELETE '+s.length+' नावे / '+files+' फाईल्स कायमच्या डिलीट होतील. पुढे जायचे?':'MERGE '+s.length+' नावे / '+files+' फाईल्स -> '+target+' ?';
if(!confirm(msg))return;
try{const r=await fetch('/serials/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({t:T,action:a,keys:s.map(li=>li.dataset.key),target:target})});
const j=await r.json();if(j.ok){alert('✅ '+j.files+' फाईल्स');location.reload()}else alert('❌ '+(j.error||'failed'))}catch(e){alert('❌ '+e)}}
apply();
</script></body></html>"""


def build_serials_page(rows):
    yes = sum(1 for r in rows if r[3])
    rows = sorted(rows, key=lambda r: (-r[2], (r[1] or "").lower()))  # most files first
    items = "".join(
        f'<li data-key="{html.escape(r[0], quote=True)}" data-name="{html.escape(r[1] or "", quote=True)}" data-n="{r[2]}" data-p="{1 if r[3] else 0}">'
        f'<input type="checkbox">{"✅" if r[3] else "❌"} {html.escape(r[1] or "")} <span class="n">({r[2]} files)</span></li>'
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


@routes.post("/serials/action")
async def serials_action(request):
    """Delete or merge serial titles from the /serials page (admin link token required)."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "bad request"}, status=400)
    if not hmac.compare_digest(sign("serials").encode(), str(data.get("t", "")).encode()):
        return web.json_response({"ok": False, "error": "invalid link"}, status=403)
    valid = {r[0] for r in await db.serial_status()}
    keys = [k for k in (data.get("keys") or []) if isinstance(k, str) and k in valid][:2000]
    if not keys:
        return web.json_response({"ok": False, "error": "nothing selected"})
    action = data.get("action")
    if action == "delete":
        n = await db.delete_titles(keys)
        await log_ch(f"🗑 Serials page: deleted <b>{n}</b> files of {len(keys)} title(s)")
    elif action == "merge":
        target = str(data.get("target") or "").strip()
        if not (2 <= len(target) <= 100) or not words(target):
            return web.json_response({"ok": False, "error": "invalid name"})
        n = await db.merge_titles(keys, target)
        await log_ch(f"🔗 Serials page: merged {len(keys)} title(s) into <b>{target}</b> ({n} files)")
    else:
        return web.json_response({"ok": False, "error": "unknown action"})
    return web.json_response({"ok": True, "files": n})


# --------------------------------------------------------------------------- /pay : opens the UPI app with the amount filled in
PAY_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pay __AMOUNT__</title>
<style>
body{margin:0;background:#0f1115;color:#e8e8e8;font-family:system-ui,sans-serif;padding:22px;max-width:520px;margin:auto;text-align:center}
h1{font-size:1.3rem}.big{font-size:2.2rem;font-weight:700;margin:10px 0}.muted{color:#9aa;font-size:.9rem;line-height:1.5}
a.btn{display:block;background:#1fa65a;color:#fff;text-decoration:none;border-radius:12px;padding:16px;font-size:1.15rem;font-weight:600;margin:18px 0}
code{background:#171a21;padding:4px 8px;border-radius:6px;user-select:all}
</style></head><body>
<h1>__PLAN__</h1><div class="big">Rs __AMOUNT__</div>
<a class="btn" id="go" href="__LINK__">📲 Pay with UPI app</a>
<p class="muted">UPI ID: <code>__UPI__</code><br>Order ID: <code>__OID__</code></p>
<p class="muted">The amount is filled in for you. If nothing opens, copy the UPI ID and pay Rs __AMOUNT__ manually
(open this page in your browser using the menu).<br><br>After paying, go back to the bot and send the payment screenshot.</p>
<script>setTimeout(function(){location.href=document.getElementById('go').href},500)</script>
</body></html>"""


@routes.get("/pay/{oid}/{token}")
async def pay_page(request):
    oid = request.match_info["oid"]
    if not hmac.compare_digest(sign("pay" + oid).encode(), request.match_info["token"].encode()):
        raise web.HTTPForbidden(text="Invalid link")
    o = await db.meta.orders.find_one({"_id": oid})
    if not o:
        raise web.HTTPNotFound(text="Order not found")
    amount = (re.search(r"\d+(?:\.\d+)?", o["price"]) or [o["price"]])[0]
    link = upi_link(o["price"], Config.UPI_ID, Config.UPI_NAME, oid)
    body = (PAY_HTML.replace("__PLAN__", html.escape(o["plan"])).replace("__AMOUNT__", html.escape(str(amount)))
            .replace("__LINK__", html.escape(link, quote=True)).replace("__UPI__", html.escape(Config.UPI_ID))
            .replace("__OID__", html.escape(oid)))
    return web.Response(text=body, content_type="text/html")


# --------------------------------------------------------------------------- /list : public serial list (no link token needed)
LIST_HTML = """<!doctype html><html lang="mr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Serial List</title>
<style>
body{margin:0;background:#0f1115;color:#e8e8e8;font-family:system-ui,sans-serif;padding:14px;max-width:900px;margin:auto}
h1{font-size:1.35rem;margin:6px 0}.sub{color:#9aa;font-size:.9rem;margin-bottom:12px;line-height:1.5}
input{width:100%;box-sizing:border-box;background:#171a21;color:#e8e8e8;border:1px solid #333;border-radius:10px;padding:11px;font-size:1rem}
.az{display:flex;flex-wrap:wrap;gap:6px;margin:12px 0}.az a{background:#1e2430;color:#e8e8e8;text-decoration:none;border-radius:8px;padding:7px 10px;font-size:.95rem}
h2{color:#6ab3f3;margin:22px 0 6px;font-size:1.2rem}
ul{list-style:none;padding:0;margin:0}li{padding:8px 4px;border-bottom:1px solid #1b1f29;word-break:break-word}.n{color:#9aa;font-size:.85rem}
.req{background:#171a21;border-radius:10px;padding:12px;margin:14px 0;font-size:.95rem;line-height:1.5}
.req a{color:#6ab3f3}
</style></head><body>
<h1>📚 सिरियल यादी</h1>
<div class="sub">एकूण सिरियल्स: <b>__TOTAL__</b> · फाईल्स: <b>__FILES__</b> · अपडेट: __TIME__</div>
<input type="text" id="q" placeholder="सिरियल शोधा..." oninput="apply()">
<div class="az">__AZ__</div>
<div class="req">तुम्हाला हवा असलेला सिरियल यादीत नाही? बॉटमध्ये लिहा: <b>/request सिरियलचे नाव</b>__BOT__</div>
<div id="list">__BODY__</div>
<p class="sub" id="none" style="display:none">काही सापडले नाही.</p>
<script>
const norm=s=>s.toLowerCase().replace(/[^\\p{L}\\p{N}]+/gu,'');
const items=[...document.querySelectorAll('li')],heads=[...document.querySelectorAll('h2')];
function apply(){const q=norm(document.getElementById('q').value);let any=false;
items.forEach(li=>{const ok=!q||norm(li.dataset.name).includes(q);li.style.display=ok?'':'none';if(ok)any=true});
heads.forEach(h=>{let n=h.nextElementSibling,vis=false;[...n.children].forEach(li=>{if(li.style.display!=='none')vis=true});h.style.display=vis?'':'none';n.style.display=vis?'':'none'});
document.getElementById('none').style.display=any?'none':''}
</script></body></html>"""


def _letter(title):
    ch = (title or "#").strip()[:1].upper()
    return ch if ch.isalpha() else "#"


def build_list_page(rows, min_files, bot_username=""):
    rows = sorted((r for r in rows if r[2] >= min_files), key=lambda r: (r[1] or "").casefold())
    groups = {}
    for r in rows:
        groups.setdefault(_letter(r[1]), []).append(r)
    order = sorted(groups, key=lambda c: (c == "#", not c.isascii(), c))  # A-Z first, then other scripts, # last
    az = "".join(f'<a href="#l-{i}">{html.escape(c)}</a>' for i, c in enumerate(order))
    body = "".join(
        f'<h2 id="l-{i}">{html.escape(c)}</h2><ul>'
        + "".join(
            f'<li data-name="{html.escape(r[1] or "", quote=True)}">{html.escape(r[1] or "")} <span class="n">({r[2]} files)</span></li>'
            for r in groups[c]
        )
        + "</ul>"
        for i, c in enumerate(order)
    )
    ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d-%m-%Y %I:%M %p")
    bot = f' · <a href="https://t.me/{html.escape(bot_username)}">@{html.escape(bot_username)}</a>' if bot_username else ""
    return (LIST_HTML.replace("__TOTAL__", str(len(rows))).replace("__FILES__", str(sum(r[2] for r in rows)))
            .replace("__TIME__", ist).replace("__AZ__", az).replace("__BODY__", body).replace("__BOT__", bot))


@routes.get("/list")
async def list_page(request):
    client = state.get("main")
    username = client.me.username if client and getattr(client, "me", None) else ""
    return web.Response(text=build_list_page(await db.serial_status(), Config.LIST_MIN_FILES, username), content_type="text/html")


def make_app():
    app = web.Application()
    app.add_routes(routes)
    return app
