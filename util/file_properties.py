#Thanks @DeletedFromEarth for helping in this journey 
from pyrogram import Client
from typing import Any, Optional
from pyrogram.types import Message
from pyrogram.file_id import FileId
from pyrogram.raw.types.messages import Messages
from server.exceptions import FIleNotFound


async def parse_file_id(message: "Message") -> Optional[FileId]:
    media = get_media_from_message(message)
    if media:
        return FileId.decode(media.file_id)

async def parse_file_unique_id(message: "Message") -> Optional[str]:
    media = get_media_from_message(message)
    if media:
        return media.file_unique_id

async def get_file_ids(client: Client, chat_id: int, id: int) -> Optional[FileId]:
    message = await client.get_messages(chat_id, id)
    if message.empty:
        raise FIleNotFound
    media = get_media_from_message(message)
    if not media:
        raise FIleNotFound
    file_unique_id = await parse_file_unique_id(message)
    file_id = await parse_file_id(message)
    setattr(file_id, "file_size", getattr(media, "file_size", 0))
    setattr(file_id, "mime_type", getattr(media, "mime_type", ""))
    setattr(file_id, "file_name", getattr(media, "file_name", ""))
    setattr(file_id, "unique_id", file_unique_id)
    return file_id

_file_cache = {}            # (client id, chat, message id) -> (expires, FileId)
_FILE_CACHE_TTL = 20 * 60
_FILE_CACHE_MAX = 3000


async def get_file_ids_cached(client: Client, chat_id: int, id: int) -> Optional[FileId]:
    """get_file_ids with a short RAM cache: the watch page, the sound fix and the media check all need the
    same message, and asking Telegram again every time made the page slow."""
    import time
    key = (client_key(client), int(chat_id), int(id))
    hit = _file_cache.get(key)
    now = time.monotonic()
    if hit and hit[0] > now:
        return hit[1]
    file_id = await get_file_ids(client, chat_id, id)
    if len(_file_cache) >= _FILE_CACHE_MAX:
        for k in [k for k, v in _file_cache.items() if v[0] <= now]:
            _file_cache.pop(k, None)
        if len(_file_cache) >= _FILE_CACHE_MAX:
            _file_cache.clear()
    _file_cache[key] = (now + _FILE_CACHE_TTL, file_id)
    return file_id



async def cache_file_id_from_message(client: Client, chat_id: int, message: "Message") -> Optional[FileId]:
    """Pre-warm _file_cache directly from an already-fetched Message (e.g. send_cached_media result)
    so the very first stream / watch request skips a redundant Telegram get_messages round-trip."""
    import time
    if not message or getattr(message, "empty", False):
        return None
    media = get_media_from_message(message)
    if not media:
        return None
    file_id = await parse_file_id(message)
    if not file_id:
        return None
    setattr(file_id, "file_size", getattr(media, "file_size", 0))
    setattr(file_id, "mime_type", getattr(media, "mime_type", ""))
    setattr(file_id, "file_name", getattr(media, "file_name", ""))
    setattr(file_id, "unique_id", getattr(media, "file_unique_id", ""))
    key = (client_key(client), int(chat_id), int(message.id))
    now = time.monotonic()
    if len(_file_cache) >= _FILE_CACHE_MAX:
        for k in [k for k, v in _file_cache.items() if v[0] <= now]:
            _file_cache.pop(k, None)
        if len(_file_cache) >= _FILE_CACHE_MAX:
            _file_cache.clear()
    _file_cache[key] = (now + _FILE_CACHE_TTL, file_id)
    return file_id


def forget_file(id: int) -> None:
    """Drop every cached copy of one message (it was deleted or its reference expired)."""
    for k in [k for k in _file_cache if k[2] == int(id)]:
        _file_cache.pop(k, None)


def client_key(client) -> int:
    return hash(client)


def get_media_from_message(message: "Message") -> Any:
    media_types = (
        "audio",
        "document",
        "photo",
        "sticker",
        "animation",
        "video",
        "voice",
        "video_note",
    )
    for attr in media_types:
        media = getattr(message, attr, None)
        if media:
            return media


def get_hash(media_msg: Message) -> str:
    media = get_media_from_message(media_msg)
    return getattr(media, "file_unique_id", "")[:6]

def get_name(media_msg: Message) -> str:
    media = get_media_from_message(media_msg)
    return getattr(media, 'file_name', "")

def get_media_file_size(m):
    media = get_media_from_message(m)
    return getattr(media, "file_size", 0)
