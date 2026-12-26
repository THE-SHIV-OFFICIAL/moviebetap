import os
import sys
import time
import signal
import asyncio
import logging
import logging.config
from aiohttp import web

# Load logging configuration
if os.path.exists("logging.conf"):
    logging.config.fileConfig("logging.conf")
logging.getLogger().setLevel(logging.INFO)
logging.getLogger("pyrogram").setLevel(logging.ERROR)

from info import PORT, URL, ON_HEROKU
from utils import temp
from database.api_db import api_db
from ftmbotzx_botz import FtmbotzxBot
from ftmbotzx_botz.clients import initialize_clients
from plugins import web_server
from util.keepalive import ping_server

logger = logging.getLogger("api_server")
_stop_event = asyncio.Event()


def _track_task(coro, name):
    task = asyncio.create_task(coro, name=name)
    def _done(t):
        try:
            exc = t.exception()
            if exc:
                logger.error("Background task %s crashed: %s", name, exc, exc_info=exc)
        except asyncio.CancelledError:
            pass
    task.add_done_callback(_done)
    return task


async def _buffer_flush_worker():
    """Flush API hit/usage RAM buffers to MongoDB every 5 seconds."""
    while not _stop_event.is_set():
        await asyncio.sleep(5)
        try:
            await api_db.flush_buffers()
        except Exception as e:
            logger.warning("API buffer flush error: %s", e)


async def _watchdog():
    """Self-healing watchdog for standalone API delivery service."""
    fail_count = 0
    while not _stop_event.is_set():
        temp.LAST_HEARTBEAT = time.time()
        await asyncio.sleep(20)
        try:
            if not getattr(FtmbotzxBot, "is_connected", False):
                fail_count += 1
                temp.BOT_HEALTHY = False
                logger.warning("API Telegram client disconnected (fail %d/3)", fail_count)
            else:
                await asyncio.wait_for(FtmbotzxBot.get_me(), timeout=20)
                fail_count = 0
                temp.BOT_HEALTHY = True
                temp.LAST_HEARTBEAT = time.time()
        except Exception as e:
            fail_count += 1
            temp.BOT_HEALTHY = False
            logger.warning("API watchdog check failed (%d/3): %s", fail_count, e)

        if fail_count == 2:
            logger.warning("Attempting soft reconnect of API Telegram client...")
            try:
                await FtmbotzxBot.stop()
            except Exception:
                pass
            try:
                await asyncio.wait_for(FtmbotzxBot.start(), timeout=30)
                temp.BOT_HEALTHY = True
                fail_count = 0
                logger.info("API Telegram client reconnected successfully.")
            except Exception as e:
                logger.error("Soft reconnect failed: %s", e)
        elif fail_count >= 3:
            logger.critical("API Telegram client unresponsive 3x. Flushing buffers and exiting for restart...")
            try:
                await asyncio.wait_for(api_db.flush_buffers(), timeout=10)
            except Exception:
                pass
            os._exit(1)


async def main():
    temp.LAST_HEARTBEAT = time.time()
    temp.BOT_HEALTHY = False

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _stop_event.set)
        except NotImplementedError:
            pass

    # 1. Start HTTP server immediately so Railway /health passes during boot
    app = web.AppRunner(await web_server())
    await app.setup()
    site = web.TCPSite(app, "0.0.0.0", PORT)
    await site.start()
    logger.info("Standalone API web server listening on 0.0.0.0:%s", PORT)

    # 2. Connect lightweight Telegram client (no_updates=True, in_memory=True)
    await FtmbotzxBot.start()
    me = await FtmbotzxBot.get_me()
    temp.ME = me.id
    temp.U_NAME = me.username
    temp.B_NAME = me.first_name
    temp.BOT_HEALTHY = True
    temp.LAST_HEARTBEAT = time.time()
    logger.info("API Telegram client started as @%s (no_updates=True)", me.username)

    # 3. Initialize extra MULTI_TOKEN helper clients for fast streaming
    await initialize_clients()

    # 4. Ensure API DB indexes exist (read/write shared MongoDB)
    try:
        await api_db.ensure_indexes()
    except Exception as e:
        logger.warning("api_db.ensure_indexes warning: %s", e)

    # 5. Start background workers
    tasks = [
        _track_task(_buffer_flush_worker(), "api_buffer_flush"),
        _track_task(_watchdog(), "api_watchdog"),
    ]
    is_railway = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_PUBLIC_DOMAIN"))
    if (ON_HEROKU or is_railway) and URL:
        tasks.append(_track_task(ping_server(), "keepalive"))

    logger.info("Standalone API server is READY. Running independently of the main Bot.")
    await _stop_event.wait()

    logger.info("Shutting down API server gracefully...")
    for t in tasks:
        t.cancel()
    try:
        await asyncio.wait_for(api_db.flush_buffers(), timeout=10)
    except Exception:
        pass
    try:
        await FtmbotzxBot.stop()
    except Exception:
        pass
    try:
        await app.cleanup()
    except Exception:
        pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
