"""1) The bot works only in your own group(s).  2) It reacts to every message with an emoji."""
import asyncio
import logging
import random

from pyrogram import Client, filters, raw

from config import Config
from core import db

log = logging.getLogger("guard")

# Telegram accepts only its standard reaction emojis.
EMOJIS = ["👍", "❤", "🔥", "🥰", "👏", "😁", "🎉", "🤩", "👌", "😍", "💯", "⚡", "🏆", "😎", "🤗", "🫡"]
_tasks = set()


def allowed_chat(chat_id):
    """Your group(s), plus channels/groups the bot itself uses."""
    if not Config.ALLOWED_GROUPS:  # not configured yet: no restriction
        return True
    return (
        chat_id in Config.ALLOWED_GROUPS
        or chat_id in db.channels
        or chat_id in (Config.LOG_CHANNEL, Config.BIN_CHANNEL)
    )


# group=-10 runs before every other handler
@Client.on_message(filters.group, group=-10)
async def only_my_group(client, m):
    if allowed_chat(m.chat.id):
        return
    try:
        await m.reply("🚫 This bot works only in its own group.")
    except Exception:
        pass
    try:
        await client.leave_chat(m.chat.id)
    except Exception as e:
        log.warning("could not leave %s: %s", m.chat.id, e)
    m.stop_propagation()


async def _react(client, chat_id, msg_id):
    try:
        await client.invoke(
            raw.functions.messages.SendReaction(
                peer=await client.resolve_peer(chat_id),
                msg_id=msg_id,
                reaction=[raw.types.ReactionEmoji(emoticon=random.choice(EMOJIS))],
            )
        )
    except Exception as e:  # e.g. reactions are switched off in the group
        log.debug("reaction failed in %s: %s", chat_id, e)


@Client.on_message((filters.private | filters.group) & filters.incoming & ~filters.service, group=-9)
async def react(client, m):
    if m.from_user and m.from_user.id in db.banned_users:
        return
    task = asyncio.create_task(_react(client, m.chat.id, m.id))  # never delays the search
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
