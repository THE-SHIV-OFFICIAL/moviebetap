import os
import logging
from pyrogram import Client
from info import API_ID, API_HASH, BOT_TOKEN, SLEEP_THRESHOLD

logger = logging.getLogger(__name__)

# Dedicated token optional: set API_BOT_TOKEN so the API server never conflicts
# with the main Bot's session. Falls back to BOT_TOKEN in memory with no_updates=True.
API_CLIENT_TOKEN = os.environ.get("API_BOT_TOKEN", "").strip() or BOT_TOKEN

multi_clients = {}
work_loads = {}

FtmbotzxBot = Client(
    "amamaa9_api_client",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=API_CLIENT_TOKEN,
    sleep_threshold=SLEEP_THRESHOLD,
    workers=20,
    no_updates=True,
    in_memory=True,
)

# Backward compatibility
ftmbotzxBot = FtmbotzxBot
