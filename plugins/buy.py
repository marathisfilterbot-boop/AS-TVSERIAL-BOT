"""Buying a plan: choose a plan -> pay by UPI -> send the payment screenshot -> an admin approves -> the plan starts."""
import logging
import re
import time

from pyrogram import Client, filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

import core
from config import Config
from core import admin_link, admin_only, db, is_admin, main_bot, mention, not_banned, plans_markup, plans_text, until_text
from utils import esc, make_qr, sign, upi_link

log = logging.getLogger("buy")

TERMS = (
    "📜 <b>Terms & Conditions</b>\n\n"
    "• Payments are non-refundable.\n"
    "• A plan starts only after an admin has verified your payment.\n"
    "• Every plan has a daily file limit and a total file limit; the plan ends when the days or the files run out, "
    "whichever comes first.\n"
    "• Buying the same plan again adds days and files. Buying a different plan starts that plan fresh.\n"
    "• If the service stops working, no compensation is provided.\n"
    "• Fake or edited screenshots lead to a permanent ban.\n\n"
    "Need help? Contact the admin."
)


def _plan(name):
    return next((p for p in Config.PLANS if p["name"] == name), None)


def _amount(price):
    m = re.search(r"\d+(?:\.\d+)?", price or "")
    return m.group(0) if m else (price or "")


async def _edit(cb, text, markup):
    try:
        if cb.message.photo:
            await cb.message.edit_caption(text, reply_markup=markup)
        else:
            await cb.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
    except MessageNotModified:
        pass


def _pay_text(plan, oid, qr=False):
    text = (
        f"{plan.get('emoji', '💳')} <b>{esc(plan['name']).upper()}</b>  ·  <b>{esc(plan['price'])}</b>\n"
        f"<blockquote>📅 {plan['days']} days\n📥 {plan['daily']} files / day\n📦 {plan['total']} files in total</blockquote>\n"
        f"<b>Step 1 · Pay</b>\n"
    )
    if qr:
        text += (
            f"📷 Scan this QR with any UPI app - <b>Rs {esc(_amount(plan['price']))}</b> is filled in automatically.\n"
            "📱 On this phone? Tap <b>Pay with UPI app</b> below.\n"
        )
    else:
        text += f"💰 Amount: <b>Rs {esc(_amount(plan['price']))}</b>\n"
    text += (
        f"🏦 UPI ID: <code>{esc(Config.UPI_ID)}</code>  <i>(tap to copy)</i>\n\n"
        f"<b>Step 2 · Send proof</b>\n"
        f"📸 Send the <b>payment screenshot</b> in this chat.\n\n"
        f"<b>Step 3 · Done</b>\n"
        f"⚡ Your plan starts as soon as an admin verifies the payment.\n\n"
        f"🧾 Order ID: <code>{oid}</code>"
    )
    return text


def pay_url(oid):
    return f"{Config.URL}/pay/{oid}/{sign('pay' + oid)}" if Config.URL.startswith("http") else ""


# --------------------------------------------------------------------------- buttons
@Client.on_callback_query(filters.regex(r"^pl#"))
async def plan_buttons(client, cb):
    parts = cb.data.split("#")
    act = parts[1]
    if act in ("ok", "no"):
        return await _decide(client, cb, act, parts[2] if len(parts) > 2 else "")
    if cb.from_user.id in db.banned_users:
        return await cb.answer("You are banned.", show_alert=True)
    if not db.on("premium"):
        return await cb.answer("Premium plans are currently disabled.", show_alert=True)

    if act == "buy":
        try:
            plan = Config.PLANS[int(parts[2])]
        except (IndexError, ValueError):
            return await cb.answer("Unknown plan.", show_alert=True)
        oid = await db.new_order(cb.from_user.id, cb.from_user.first_name or "", plan)
        rows = []
        if pay_url(oid):
            rows.append([Btn("📲 Pay with UPI app", url=pay_url(oid))])
        rows += [[Btn("💬 Contact Admin", url=admin_link())], [Btn("⬅️ Back", callback_data="pl#back")]]
        markup = Markup(rows)
        await cb.answer()
        qr = make_qr(upi_link(plan["price"], Config.UPI_ID, Config.UPI_NAME, oid))
        if qr:
            try:
                await cb.message.delete()
            except Exception:
                pass
            return await client.send_photo(cb.from_user.id, qr, caption=_pay_text(plan, oid, True), reply_markup=markup)
        return await _edit(cb, _pay_text(plan, oid), markup)
    if act == "back":
        await cb.answer()
        text = await plans_text(client, cb.from_user.id)
        if cb.message.photo:  # the payment screen is a photo (QR): replace it with the plans list
            try:
                await cb.message.delete()
            except Exception:
                pass
            return await client.send_message(cb.from_user.id, text, reply_markup=plans_markup(), disable_web_page_preview=True)
        return await _edit(cb, text, plans_markup())
    if act == "my":
        await cb.answer()
        return await cb.message.reply(await core.myplan_text(client, cb.from_user.id))
    if act == "ref" and db.on("referral"):
        await cb.answer()
        return await cb.message.reply(await core.refer_text(client, cb.from_user.id))
    if act == "terms":
        await cb.answer()
        return await cb.message.reply(TERMS)
    await cb.answer()


# --------------------------------------------------------------------------- payment screenshot from the buyer
async def _has_order(_, __, m):
    if not m.from_user or (m.caption or "").startswith(("/", "!", ".")):
        return False
    if m.document and not (m.document.mime_type or "").startswith("image/"):
        return False
    return bool(await db.open_order(m.from_user.id))


has_order = filters.create(_has_order)


@Client.on_message(filters.private & (filters.photo | filters.document) & has_order & not_banned)
async def payment_proof(client, m):
    o = await db.open_order(m.from_user.id)
    plan = _plan(o["plan"]) if o else None
    if not o or not plan or not await db.claim_order(o["_id"], "await_proof", "pending", proof_ts=time.time()):
        return
    info = (
        f"🧾 <b>Payment proof</b>\nOrder: <code>{o['_id']}</code>\n"
        f"👤 {mention(m.from_user)} (<code>{m.from_user.id}</code>)\n"
        f"💎 {esc(plan['name'])} — {esc(plan['price'])}"
    )
    markup = Markup([[Btn("✅ Approve", callback_data=f"pl#ok#{o['_id']}"), Btn("❌ Reject", callback_data=f"pl#no#{o['_id']}")]])
    delivered = 0
    for target in list(Config.ADMINS) + ([Config.LOG_CHANNEL] if Config.LOG_CHANNEL else []):
        try:
            await m.copy(target, caption=info, reply_markup=markup)
            delivered += 1
        except Exception as e:
            log.warning("could not forward proof to %s: %s", target, e)
    if not delivered:  # nobody could be reached: let the buyer try again / contact the admin
        await db.claim_order(o["_id"], "pending", "await_proof")
        return await m.reply(f"❌ Could not reach the admin right now. Please contact @{Config.ADMIN_CONTACT}.")
    await m.reply(
        f"✅ Screenshot received for order <code>{o['_id']}</code>.\n"
        f"An admin will verify it and start your <b>{esc(plan['name'])}</b> plan. You will get a message here. 🙏"
    )


# --------------------------------------------------------------------------- admin decision
async def _decide(client, cb, act, oid):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Only admins can do this.", show_alert=True)
    ok = act == "ok"
    o = await db.claim_order(oid, "pending", "approved" if ok else "rejected", by=cb.from_user.id, done=time.time())
    if not o:
        return await cb.answer("This order was already handled.", show_alert=True)
    plan = _plan(o["plan"])
    if ok and not plan:
        await db.claim_order(oid, "approved", "pending")
        return await cb.answer("This plan no longer exists in the config.", show_alert=True)
    if ok:
        until, left = await db.grant_plan(o["uid"], plan)
        note = (
            f"🎉 Payment verified! Your <b>{esc(plan['name'])}</b> plan is active until {until_text(until)}.\n"
            f"{plan['daily']} files/day · {left} files in total. Enjoy! /myplan"
        )
        suffix = f"✅ Approved by {mention(cb.from_user)}"
    else:
        note = (
            f"❌ We could not verify the payment for order <code>{oid}</code>.\n"
            f"If you have paid, please contact @{Config.ADMIN_CONTACT} with your screenshot."
        )
        suffix = f"❌ Rejected by {mention(cb.from_user)}"
    try:
        await client.send_message(o["uid"], note)
    except Exception:
        suffix += " (could not message the user)"
    await cb.answer("Done.")
    try:
        old = cb.message.caption.html if cb.message.caption else (cb.message.text.html if cb.message.text else "")
        if cb.message.caption or cb.message.photo or cb.message.document:
            await cb.message.edit_caption(f"{old}\n\n{suffix}", reply_markup=None)
        else:
            await cb.message.edit_text(f"{old}\n\n{suffix}", reply_markup=None)
    except Exception:
        pass
    await core.log_ch(f"{'💎 Plan sold' if ok else '🚫 Order rejected'}: <code>{oid}</code> — {esc(o['plan'])} for <code>{o['uid']}</code> ({suffix})")


@Client.on_message(filters.command("orders") & admin_only & main_bot)
async def pending_orders(client, m):
    rows = await db.pending_orders()
    if not rows:
        return await m.reply("No orders are waiting for approval.")
    now = time.time()
    lines = [
        f"• <code>{r['_id']}</code> — {esc(r['plan'])} {esc(r['price'])} — <code>{r['uid']}</code> {esc(r.get('name', ''))} "
        f"({int((now - r.get('proof_ts', r['ts'])) // 60)} min ago)"
        for r in rows
    ]
    await m.reply("🧾 <b>Orders waiting for approval</b>\n" + "\n".join(lines) +
                  "\n\nTo approve one that you can no longer see: <code>/addplan user_id plan_number</code>")
