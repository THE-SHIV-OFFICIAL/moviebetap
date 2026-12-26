#Thanks @DeletedFromEarth for helping in this journey
import asyncio
import logging
import os
import aiohttp
from info import PING_INTERVAL, URL

logger = logging.getLogger("keepalive")


def _resolve_ping_url() -> str:
    railway_domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if railway_domain:
        return f"https://{railway_domain.rstrip('/')}/health"
    base = (URL or "").strip()
    if not base:
        return ""
    if base.endswith("/health"):
        return base
    return base.rstrip("/") + "/health"


async def ping_server():
    sleep_time = max(60, int(PING_INTERVAL or 300))
    target = _resolve_ping_url()
    if not target:
        logger.warning("Keepalive disabled: no server URL configured.")
        return

    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            await asyncio.sleep(sleep_time)
            try:
                async with session.get(target) as resp:
                    logger.info("Pinged server %s -> status %s", target, resp.status)
            except asyncio.TimeoutError:
                logger.warning("Keepalive timeout reaching %s", target)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("Keepalive ping failed (%s): %s", target, e)
