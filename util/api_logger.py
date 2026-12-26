import os
import time
import html
import asyncio
import logging
import aiohttp
from info import BOT_TOKEN, LOG_CHANNEL

logger = logging.getLogger("api_logger")

_BOT_TOKEN = (os.environ.get("API_LOGGER_BOT_TOKEN", "").strip() or BOT_TOKEN or "").strip()
_session = None
_recent = {}          # (action, item_id, ip) -> timestamp
_DEDUPE_SEC = 60.0


async def _get_session():
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5))
    return _session


def _should_log(key) -> bool:
    now = time.time()
    if len(_recent) > 4000:
        cutoff = now - _DEDUPE_SEC
        for k in [k for k, ts in _recent.items() if ts < cutoff]:
            _recent.pop(k, None)
    last = _recent.get(key, 0.0)
    if now - last < _DEDUPE_SEC:
        return False
    _recent[key] = now
    return True


async def _send(text: str):
    if not _BOT_TOKEN or not LOG_CHANNEL:
        return
    url = f"https://api.telegram.org/bot{_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": LOG_CHANNEL,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        sess = await _get_session()
        async with sess.post(url, json=payload) as resp:
            if resp.status >= 400:
                body = await resp.text()
                logger.warning("API logger Telegram HTTP %s: %s", resp.status, body[:200])
    except Exception as e:
        logger.debug("API logger send skipped: %s", e)


def log_api_media_event(action: str, title: str, item_id: str, ip: str = "-",
                        size: str = "", extra: str = "", source: str = "API"):
    """Fire-and-forget log to LOG_CHANNEL via Main Bot (deduped 60s per action/item/ip)."""
    if not _BOT_TOKEN or not LOG_CHANNEL:
        return
    if not _should_log((action, str(item_id), str(ip))):
        return
    icon = "▶️" if "watch" in action.lower() else ("📥" if "download" in action.lower() else "🔗")
    safe_title = html.escape(str(title or "Unknown")[:180])
    safe_id = html.escape(str(item_id or "-"))
    safe_ip = html.escape(str(ip or "-"))
    safe_src = html.escape(str(source or "API"))
    lines = [
        f"{icon} <b>API {html.escape(action)}</b>",
        f"<b>Movie:</b> <code>{safe_title}</code>",
        f"<b>ID:</b> <code>{safe_id}</code>",
        f"<b>Source:</b> {safe_src} | <b>IP:</b> <code>{safe_ip}</code>",
    ]
    if size:
        lines.append(f"<b>Size:</b> <code>{html.escape(str(size))}</code>")
    if extra:
        lines.append(f"<b>Info:</b> {html.escape(str(extra))}")
    text = "\n".join(lines)
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_send(text))
    except RuntimeError:
        pass
