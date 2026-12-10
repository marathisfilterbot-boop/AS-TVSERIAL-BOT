# Auto-delete "X joined the group" / "X left the group" service messages.
# Bot must be ADMIN in the group with "Delete messages" permission.
from pyrogram import Client, filters


@Client.on_message(filters.group & (filters.new_chat_members | filters.left_chat_member), group=-5)
async def _clean_service(client, message):
    try:
        await message.delete()
    except Exception:
        pass
