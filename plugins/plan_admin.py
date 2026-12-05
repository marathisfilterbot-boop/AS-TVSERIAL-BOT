"""Admin: change premium plans (price, days, daily limit, total files) from the bot - no code edit needed."""
import re

from pyrogram import Client, filters

import core
from config import Config
from core import admin_only, db, main_bot, mention
from utils import esc

HELP = (
    "💎 <b>Edit premium plans</b>\n\n"
    "{plans}\n\n"
    "<b>Change a plan</b>\n"
    "<code>/editplan 2 daily=60</code>\n"
    "<code>/editplan 2 total=1500 | price=Rs 99 | days=30</code>\n"
    "Fields: <code>daily</code> (files per day), <code>total</code> (files in the whole plan), "
    "<code>days</code>, <code>price</code>, <code>name</code>, <code>emoji</code>, <code>badge</code>\n\n"
    "• A new <b>total</b> applies to people who buy after this. To also change people who are on the plan "
    "right now, add <code>now</code> at the end: <code>/editplan 2 total=1500 now</code>\n"
    "• A new <b>daily</b> limit applies to everybody on the plan at once.\n\n"
    "<b>New plan:</b> <code>/newplan 6 Months | 180 | Rs 349 | 80 | 8000</code>\n"
    "(name | days | price | files per day | total files)\n"
    "<b>Remove a plan:</b> <code>/delplan 4</code> (only when nobody is on it)"
)


def plan_line(i, p):
    return (
        f"<b>{i}. {esc(p.get('emoji', '💎'))} {esc(p['name'])}</b> — {esc(p['price'])}\n"
        f"    {p['days']} days · {p['daily']} files/day · {p['total']} files in total"
        + (f" · {esc(p['badge'])}" if p.get("badge") else "")
    )


def plans_overview():
    return "\n".join(plan_line(i, p) for i, p in enumerate(Config.PLANS, 1)) or "No plans."


def _int(value, lo, hi, label):
    if not re.fullmatch(r"\d{1,9}", value or ""):
        return None, f"{label} must be a number"
    n = int(value)
    if not lo <= n <= hi:
        return None, f"{label} must be between {lo} and {hi}"
    return n, None


def set_field(plans, plan, key, value, orig=None):
    """Check one change and apply it to `plan`. Returns an error text or None."""
    key, value = key.strip().lower(), value.strip()
    if key in ("daily", "total", "days"):
        n, err = _int(value, 1, {"daily": 100000, "total": 10_000_000, "days": 3650}[key], key)
        if err:
            return err
        plan[key] = n
    elif key == "price":
        if not (1 <= len(value) <= 20) or not re.search(r"\d", value):
            return "price must contain the amount, e.g. Rs 99"
        plan["price"] = value
    elif key == "name":
        if not (1 <= len(value) <= 30):
            return "name must be 1 to 30 characters"
        if any(p is not (orig or plan) and p["name"].lower() == value.lower() for p in plans):
            return "another plan already has that name"
        plan["name"] = value
    elif key in ("emoji", "badge"):
        if len(value) > 24:
            return f"{key} is too long"
        plan[key] = value
    else:
        return f"unknown field '{esc(key)}'"
    return None


def parse_changes(spec):
    """'daily=60 | price=Rs 99' or 'daily 60' -> [('daily','60'), ('price','Rs 99')]"""
    out = []
    for part in spec.split("|"):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
        else:
            bits = part.split(None, 1)
            k, v = bits[0], bits[1] if len(bits) > 1 else ""
        out.append((k, v))
    return out


@Client.on_message(filters.command("editplan") & admin_only & main_bot)
async def edit_plan(client, m):
    parts = (m.text or "").split(None, 2)
    if len(parts) < 3 or not parts[1].isdigit() or not 1 <= int(parts[1]) <= len(Config.PLANS):
        return await m.reply(HELP.format(plans=plans_overview()))
    plan = Config.PLANS[int(parts[1]) - 1]
    old = dict(plan)
    spec = parts[2]
    apply_now = bool(re.search(r"(?:^|\s)now\s*$", spec, re.I))
    if apply_now:
        spec = re.sub(r"(?:^|\s)now\s*$", "", spec, flags=re.I)
    changes = parse_changes(spec)
    if not changes:
        return await m.reply(HELP.format(plans=plans_overview()))
    draft = dict(plan)
    for k, v in changes:
        err = set_field(Config.PLANS, draft, k, v, orig=plan)
        if err:
            return await m.reply(f"❌ {err}. Nothing was changed.")
    plan.update(draft)  # all changes are valid: apply them together
    notes = []
    if plan["name"] != old["name"]:
        await db.rename_plan(old["name"], plan["name"])
        notes.append("People who are on this plan were moved to the new name.")
    if plan["total"] != old["total"]:
        if apply_now:
            n = await db.add_plan_files(plan["name"], plan["total"] - old["total"])
            notes.append(f"{n} people who are on the plan now got {plan['total'] - old['total']:+d} files.")
        else:
            notes.append("The new total counts for new purchases. Add <code>now</code> to change current members too.")
    await db.save_plans()
    await m.reply("✅ <b>Plan updated</b>\n\n" + plan_line(int(parts[1]), plan) + ("\n\n" + "\n".join(notes) if notes else ""))
    await core.log_ch(f"💎 Plan edited by {mention(m.from_user)}: {esc(old['name'])} → {esc(plan['name'])} ({m.text})")


@Client.on_message(filters.command("newplan") & admin_only & main_bot)
async def new_plan(client, m):
    parts = (m.text or "").split(None, 1)
    fields = [x.strip() for x in parts[1].split("|")] if len(parts) > 1 else []
    if len(fields) != 5:
        return await m.reply(HELP.format(plans=plans_overview()))
    plan = {"name": "", "days": 0, "price": "", "daily": 0, "total": 0, "emoji": "💎", "badge": ""}
    for key, value in zip(("name", "days", "price", "daily", "total"), fields):
        err = set_field(Config.PLANS, plan, key, value)
        if err:
            return await m.reply(f"❌ {err}. Nothing was added.")
    if any(p["name"].lower() == plan["name"].lower() for p in Config.PLANS):
        return await m.reply("❌ A plan with this name already exists.")
    Config.PLANS.append(plan)
    await db.save_plans()
    await m.reply("✅ <b>Plan added</b>\n\n" + plan_line(len(Config.PLANS), plan))


@Client.on_message(filters.command("delplan") & admin_only & main_bot)
async def del_plan(client, m):
    if len(m.command) < 2 or not m.command[1].isdigit() or not 1 <= int(m.command[1]) <= len(Config.PLANS):
        return await m.reply(HELP.format(plans=plans_overview()))
    if len(Config.PLANS) == 1:
        return await m.reply("❌ At least one plan must stay.")
    plan = Config.PLANS[int(m.command[1]) - 1]
    users, orders = await db.plan_users(plan["name"])
    if users or orders:
        return await m.reply(
            f"❌ <b>{esc(plan['name'])}</b> cannot be removed now: {users} active member(s) and {orders} unfinished order(s) use it.\n"
            "Change its price instead, or remove it after they are gone."
        )
    Config.PLANS.remove(plan)
    await db.save_plans()
    await m.reply(f"🗑 Removed <b>{esc(plan['name'])}</b>.\n\n" + plans_overview())
