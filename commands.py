"""The command list Telegram shows when someone types "/"."""
import logging

from pyrogram.types import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
)

from config import Config

log = logging.getLogger("commands")

USER = [
    ("start", "Start the bot"),
    ("help", "How to search"),
    ("about", "About this bot"),
    ("topsearch", "Top searched serials"),
    ("plans", "Premium plans"),
    ("myplan", "Your current plan"),
    ("refer", "Refer friends"),
    ("rename", "Rename a file (reply to it)"),
    ("setcaption", "Set custom caption"),
    ("viewcaption", "View your caption"),
    ("delcaption", "Delete your caption"),
    ("setthumb", "Set thumbnail (reply to a photo)"),
    ("viewthumb", "View your thumbnail"),
    ("delthumb", "Delete your thumbnail"),
    ("id", "Show chat ID and your ID"),
]
CLONE = [  # main bot only
    ("clone", "Make your own bot"),
    ("myclones", "Your clone bots"),
    ("delclone", "Delete a clone bot"),
]
GROUP = [
    ("help", "How to search"),
    ("filter", "Add a filter (group admins)"),
    ("filters", "List filters"),
    ("stop", "Remove a filter (group admins)"),
    ("stopall", "Remove all filters (group admins)"),
    ("id", "Show chat ID"),
]
ADMIN = [
    ("settings", "Bot settings"),
    ("stats", "Statistics"),
    ("logs", "Get log file"),
    ("users", "User list"),
    ("chats", "Group list"),
    ("broadcast", "Message all users"),
    ("grpbroadcast", "Message all groups"),
    ("ban", "Ban a user"),
    ("unban", "Unban a user"),
    ("banchat", "Ban a chat"),
    ("unbanchat", "Unban a chat"),
    ("connect", "Connect a file channel"),
    ("disconnect", "Disconnect a channel"),
    ("channels", "Connected channels"),
    ("index", "Index old files"),
    ("delete", "Delete files from index"),
    ("deletechannel", "Delete a channel's files"),
    ("deleteall", "Delete the whole index"),
    ("setposter", "Set serial poster"),
    ("delposter", "Delete serial poster"),
    ("posters", "List posters"),
    ("gfilter", "Add global filter"),
    ("gfilters", "List global filters"),
    ("gstop", "Remove global filter"),
    ("addfsub", "Add force-subscribe channel"),
    ("delfsub", "Remove force-subscribe channel"),
    ("fsubs", "List force-subscribe channels"),
    ("addpremium", "Give premium"),
    ("rmpremium", "Remove premium"),
    ("premiumusers", "Premium users"),
    ("clones", "All clone bots"),
    ("restart", "Restart the bot"),
]


def _cmds(items):
    return [BotCommand(name, text) for name, text in items]


async def set_commands(client, is_main=True):
    """Register the menus. A failure is logged and never stops the bot."""
    user = USER + (CLONE if is_main else [])
    jobs = [
        (user, None),
        (user, BotCommandScopeAllPrivateChats()),
        (GROUP, BotCommandScopeAllGroupChats()),
    ]
    if is_main:  # admins see everything in their own chat (Telegram limit: 100 commands)
        jobs += [(user + ADMIN, BotCommandScopeChat(chat_id=uid)) for uid in Config.ADMINS]
    for items, scope in jobs:
        try:
            if scope is None:
                await client.set_bot_commands(_cmds(items))
            else:
                await client.set_bot_commands(_cmds(items), scope=scope)
        except Exception as e:  # e.g. an admin who has never opened the bot
            log.warning("set commands failed (%s): %s", type(scope).__name__, e)
