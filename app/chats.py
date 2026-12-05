"""Lists the Telegram chats the logged-in account can see.

Used by the dashboard so channels can be picked by name instead of
typing numeric IDs.
"""

import asyncio
import logging
import time
from typing import Any

from pyrogram import Client
from pyrogram.enums import ChatType

log = logging.getLogger("tg-forwarder")

CACHE_SECONDS = 10 * 60

_TYPE_NAMES = {
    ChatType.CHANNEL: "channel",
    ChatType.SUPERGROUP: "group",
    ChatType.GROUP: "group",
    ChatType.BOT: "bot",
    ChatType.PRIVATE: "user",
}


class ChatDirectory:
    def __init__(self, client: Client):
        self.client = client
        self._chats: list[dict[str, Any]] = []
        self._photo_ids: dict[int, str] = {}
        self._photos: dict[int, bytes] = {}
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()

    async def list(self, refresh: bool = False) -> list[dict[str, Any]]:
        async with self._lock:
            stale = time.monotonic() - self._loaded_at > CACHE_SECONDS

            if refresh or stale or not self._chats:
                await self._load()

            return self._chats

    async def _load(self) -> None:
        chats = []
        photo_ids = {}

        async for dialog in self.client.get_dialogs():
            chat = dialog.chat

            if chat is None:
                continue

            title = chat.title or " ".join(
                part for part in (chat.first_name, chat.last_name) if part
            )

            chats.append(
                {
                    "id": chat.id,
                    "title": title or str(chat.id),
                    "type": _TYPE_NAMES.get(chat.type, "chat"),
                    "username": chat.username,
                    "photo": bool(chat.photo),
                }
            )

            if chat.photo:
                photo_ids[chat.id] = chat.photo.small_file_id

        self._chats = chats
        self._photo_ids = photo_ids
        self._loaded_at = time.monotonic()

        log.info("Loaded %s chats for the dashboard", len(chats))

    async def photo(self, chat_id: int) -> bytes | None:
        if chat_id in self._photos:
            return self._photos[chat_id]

        file_id = self._photo_ids.get(chat_id)

        if not file_id:
            return None

        try:
            data = await self.client.download_media(file_id, in_memory=True)
        except Exception:
            log.warning("Could not download photo for chat %s", chat_id)
            return None

        content = bytes(data.getbuffer())
        self._photos[chat_id] = content

        return content
