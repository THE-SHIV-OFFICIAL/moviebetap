from aiohttp import web
import re
import logging
import secrets
import time
import mimetypes
import asyncio
from aiohttp.http_exceptions import BadStatusLine
from ftmbotzx_botz import multi_clients, work_loads, FtmbotzxBot
from server.exceptions import FIleNotFound, InvalidHash
from zzint import StartTime, __version__
from util.custom_dl import ByteStreamer
from util.time_format import get_readable_time
from util.render_template import render_page
from util.api_logger import log_api_media_event
from info import *
from urllib.parse import quote
from util.stream_plan import parse_range
from util.file_properties import get_file_ids_cached, forget_file
from util import media_probe

routes = web.RouteTableDef()


@routes.get("/health", allow_head=True)
async def health_route_handler(request):
    """Healthcheck endpoint for Railway/Uptime monitors.
    Returns 503 if the bot disconnected or the watchdog heartbeat stalled (>90s).
    """
    from utils import temp
    connected = bool(getattr(FtmbotzxBot, "is_connected", False))
    last_hb = float(getattr(temp, "LAST_HEARTBEAT", time.monotonic()))
    hb_age = time.monotonic() - last_hb
    watchdog_ok = bool(getattr(temp, "BOT_HEALTHY", True))
    healthy = connected and watchdog_ok and hb_age < 90
    payload = {
        "status": "ok" if healthy else "unhealthy",
        "bot_connected": connected,
        "watchdog_ok": watchdog_ok,
        "heartbeat_age_sec": round(hb_age, 1),
        "uptime": get_readable_time(time.time() - StartTime),
    }
    return web.json_response(payload, status=200 if healthy else 503)


@routes.get("/", allow_head=True)
async def root_route_handler(request):
    return web.json_response(
        {
            "status": "ok",
            "brand": "BETA BOT HUB",
            "channel": "@betabot_hub",
            "support": "@betabot_support",
            "version": __version__,
            "uptime": get_readable_time(time.time() - StartTime),
            "owner": {
                "name": "SHIV",
                "username": "@sukoon_s",
                "developer_brand": "THE SHIV",
            },
            "about": {
                "name": "BETA BOTS — Movie Streaming, Auto-Filter & REST API Ecosystem",
                "biography": (
                    "An enterprise-grade automated Telegram media indexing, high-speed cloud "
                    "streaming, and TMDB-enriched movie database REST API platform engineered "
                    "and maintained by SHIV under BETA BOT HUB."
                ),
                "capabilities": [
                    "Ultra-Fast Telegram Auto-Filter & Smart Multi-Language/Quality Search",
                    "Zero-Downtime Direct Cloud Streaming & Resumable High-Speed Downloads",
                    "Automated TMDB Metadata, Poster, Rating & Duplicate-Safe Indexing",
                    "Developer REST API with Real-Time Usage Analytics & Live Web Player",
                ],
            },
            "endpoints": {
                "website_and_docs": "/site",
                "api_base": "/api/v1",
                "admin_panel": "/admin",
            },
        }
    )


_ID_HASH = re.compile(r"^([a-zA-Z0-9_-]{6})(\d+)$")
_ID_PATH = re.compile(r"^(\d+)(?:/.*)?$", re.S)       # the file name part may hold spaces


def _split_path(request: web.Request):
    """'/<hash6><id>' or '/<id>/<name>?hash=..' -> (message id, hash). Anything else is a plain 404
    (favicon.ico, robots.txt, bots scanning for /wp-login.php ... used to end as a 500 error)."""
    path = request.match_info["path"]
    match = _ID_HASH.search(path)
    if match:
        return int(match.group(2)), match.group(1)
    match = _ID_PATH.search(path)
    if not match:
        raise web.HTTPNotFound(text="Not found")
    return int(match.group(1)), request.rel_url.query.get("hash") or ""


async def _forget_stream(msg_id):
    """The stored copy of a file is gone: forget it everywhere so the API makes a fresh link next time."""
    forget_file(msg_id)
    for streamer in class_cache.values():
        streamer.cached_file_ids.pop(msg_id, None)
    try:
        from database.api_db import api_db
        await api_db.clear_stream(msg_id)
    except Exception as e:
        logging.warning("could not clear the stream link of message %s: %s", msg_id, e)


async def _checked_file(msg_id, secure_hash):
    """File properties of a stream message after the hash check (cached)."""
    try:
        fid = await get_file_ids_cached(FtmbotzxBot, int(LOG_CHANNEL), msg_id)
    except FIleNotFound:
        await _forget_stream(msg_id)
        raise web.HTTPNotFound(text="File not found")
    if not secure_hash or fid.unique_id[:6] != secure_hash:
        raise web.HTTPForbidden(text="Invalid hash")
    return fid


def _local_source(msg_id, fid, secure_hash):
    """ffmpeg reads the file through our own stream route (so it can seek without downloading everything)."""
    return f"http://127.0.0.1:{PORT}/{msg_id}/{quote(fid.file_name or 'video.mkv', safe='')}?hash={secure_hash}"


@routes.get(r"/watch/{path:.+}", allow_head=True)
async def watch_handler(request: web.Request):
    id, secure_hash = _split_path(request)
    try:
        _ip = request.headers.get('CF-Connecting-IP') or request.headers.get('X-Forwarded-For', '').split(',')[0].strip() or request.remote
        log_api_media_event('Watch', path, str(id), ip=_ip, source='Web Player')
        return web.Response(text=await render_page(id, secure_hash), content_type='text/html',
                            headers={"Cache-Control": "no-store"})
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        await _forget_stream(id)
        raise web.HTTPNotFound(text=e.message)
    except (AttributeError, BadStatusLine, ConnectionResetError):
        return web.Response(status=500, text="Connection error")
    except Exception as e:
        logging.critical(e.with_traceback(None))
        raise web.HTTPInternalServerError(text=str(e))


# ---------------------------------------------------------------- media check (which audio is inside?)
# /probe/<id>/<name>?hash=..  ->  JSON: length, video codec, audio tracks (language, codec, playable in a browser?)
# The watch page uses it to switch the sound fix on by itself and to show real track names (Hindi / English ...).
@routes.get(r"/probe/{path:.+}")
async def probe_handler(request: web.Request):
    id, secure_hash = _split_path(request)
    fid = await _checked_file(id, secure_hash)
    info = dict(await media_probe.probe(id, _local_source(id, fid, secure_hash)))
    info["container"] = media_probe.container_of(fid.file_name)
    info["sound_fix"] = bool(AAC_MODE) and info.get("ok", False) and media_probe.needs_sound_fix(info)
    info["sound_fix_available"] = bool(AAC_MODE) and bool(media_probe.ffmpeg_path())
    return web.json_response(info, headers={"Cache-Control": "public, max-age=600",
                                            "Access-Control-Allow-Origin": "*"})


# ---------------------------------------------------------------- sound fix (AAC)
# Browsers cannot decode E-AC-3 (DDP), AC-3, DTS, TrueHD ... so such files play WITHOUT sound.
# /aac/<id>/<name>?hash=..&a=<audio track>&t=<start seconds> copies the video untouched and converts only
# the audio to stereo AAC (fragmented MP4, streamed live through ffmpeg).
_AAC_SEM = None


def _aac_sem():
    global _AAC_SEM
    if _AAC_SEM is None:
        _AAC_SEM = asyncio.Semaphore(max(1, AAC_MAX_JOBS))
    return _AAC_SEM


def build_aac_cmd(src, audio=0, start=0, bitrate="192k"):
    """Kept for old callers / tests; the real builder lives in util/media_probe.py."""
    return media_probe.build_aac_cmd(src, audio, start, bitrate)


async def _drain(stream, keep):
    """Read ffmpeg's error output all the time (a full pipe would freeze ffmpeg) and keep the last part."""
    try:
        while True:
            data = await stream.read(4096)
            if not data:
                return
            keep.append(data)
            if len(keep) > 8:
                del keep[0]
    except Exception:
        return


async def _stop(proc):
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except asyncio.TimeoutError:
        pass


@routes.get(r"/aac/{path:.+}")
async def aac_handler(request: web.Request):
    if not AAC_MODE:
        raise web.HTTPNotFound(text="Sound fix is disabled.")
    exe = media_probe.ffmpeg_path()
    if not exe:
        raise web.HTTPNotImplemented(text="ffmpeg is not installed on the server. Use VLC / MX Player.")
    id, secure_hash = _split_path(request)
    try:
        audio = max(0, min(int(request.rel_url.query.get("a", 0) or 0), 15))
        start = max(0, min(int(float(request.rel_url.query.get("t", 0) or 0)), 86400))
    except ValueError:
        raise web.HTTPBadRequest(text="Bad request")
    fid = await _checked_file(id, secure_hash)
    src = _local_source(id, fid, secure_hash)

    info = await media_probe.probe(id, src)
    if info.get("ok") and info.get("audio") and audio >= len(info["audio"]):
        raise web.HTTPNotFound(text="This audio track does not exist in the file.")
    video_codec = (info.get("video") or {}).get("codec")

    sem = _aac_sem()
    try:
        await asyncio.wait_for(sem.acquire(), timeout=max(1, AAC_WAIT_SLOT))
    except asyncio.TimeoutError:
        raise web.HTTPServiceUnavailable(text="Server is busy fixing other videos. Try again in a minute.",
                                         headers={"Retry-After": "30"})
    proc, errors, drain = None, [], None
    try:
        proc = await asyncio.create_subprocess_exec(
            *media_probe.build_aac_cmd(src, audio, start, AAC_BITRATE, exe=exe, video_codec=video_codec),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        drain = asyncio.ensure_future(_drain(proc.stderr, errors))
        try:
            first = await asyncio.wait_for(proc.stdout.read(65536), timeout=60)
        except asyncio.TimeoutError:
            raise web.HTTPGatewayTimeout(text="Conversion took too long.")
        if not first:
            await _stop(proc)
            err = b"".join(errors).decode("utf-8", "ignore").strip()[-600:]
            logging.error("aac ffmpeg failed for %s: %s", id, err)
            if "matches no streams" in err or "Stream map" in err:
                raise web.HTTPNotFound(text="This audio track does not exist in the file.")
            raise web.HTTPBadGateway(text="Could not convert the audio of this file. Use VLC / MX Player.")
        resp = web.StreamResponse(status=200, headers={
            "Content-Type": "video/mp4", "Cache-Control": "no-store", "Accept-Ranges": "none",
            "X-Accel-Buffering": "no"})
        await resp.prepare(request)
        chunk = first
        while chunk:
            try:
                # a paused or vanished viewer must not hold a sound-fix slot forever; the page resumes by itself
                await asyncio.wait_for(resp.write(chunk), timeout=max(30, AAC_IDLE_TIMEOUT))
            except asyncio.TimeoutError:
                logging.info("aac stream %s closed: viewer idle", id)
                return resp
            chunk = await proc.stdout.read(65536)
        await resp.write_eof()
        return resp
    finally:
        if proc is not None:
            await _stop(proc)
        if drain is not None:
            drain.cancel()
        sem.release()


@routes.get(r"/{path:.+}", allow_head=True)
async def stream_handler(request: web.Request):
    id, secure_hash = _split_path(request)
    try:
        _rng = request.headers.get('Range', '')
        if not _rng or _rng.startswith('bytes=0-'):
            _ip = request.headers.get('CF-Connecting-IP') or request.headers.get('X-Forwarded-For', '').split(',')[0].strip() or request.remote
            log_api_media_event('Download', path, str(id), ip=_ip, source='Direct Download')
        return await media_streamer(request, id, secure_hash)
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        await _forget_stream(id)
        raise web.HTTPNotFound(text=e.message)
    except (AttributeError, BadStatusLine, ConnectionResetError):
        return web.Response(status=500, text="Connection error")
    except web.HTTPException:
        raise
    except Exception as e:
        logging.critical(e.with_traceback(None))
        raise web.HTTPInternalServerError(text=str(e))


class_cache = {}


def _disposition(file_name):
    """Header-safe file name (quotes, line breaks and non-English letters used to break the header)."""
    plain = re.sub(r'[^\x20-\x7e]|["\\]', "_", file_name) or "file"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(file_name, safe='')}"


async def media_streamer(request: web.Request, id: int, secure_hash: str):
    range_header = request.headers.get("Range", "")

    if not multi_clients or not work_loads:
        return web.Response(status=503, text="Streaming client unavailable")
    active_keys = [k for k in work_loads if k in multi_clients and multi_clients[k] is not None]
    if not active_keys:
        return web.Response(status=503, text="Streaming client unavailable")
    index = min(active_keys, key=lambda k: work_loads.get(k, 0))
    faster_client = multi_clients[index]

    if MULTI_CLIENT:
        logging.info(f"Client {index} is now serving {request.remote}")

    if faster_client in class_cache:
        tg_connect = class_cache[faster_client]
    else:
        tg_connect = ByteStreamer(faster_client)
        class_cache[faster_client] = tg_connect
    file_id = await tg_connect.get_file_properties(id)

    if file_id.unique_id[:6] != secure_hash:
        logging.debug(f"Invalid hash for message with ID {id}")
        raise InvalidHash

    file_size = file_id.file_size
    wanted = parse_range(range_header, file_size)
    if wanted is None:
        return web.Response(
            status=416,
            body="416: Range not satisfiable",
            headers={"Content-Range": f"bytes */{file_size}"},
        )
    from_bytes, until_bytes = wanted
    req_length = until_bytes - from_bytes + 1

    mime_type = file_id.mime_type
    file_name = file_id.file_name

    if mime_type:
        if not file_name:
            try:
                file_name = f"{secrets.token_hex(2)}.{mime_type.split('/')[1]}"
            except (IndexError, AttributeError):
                file_name = f"{secrets.token_hex(2)}.unknown"
    else:
        if file_name:
            mime_type = mimetypes.guess_type(file_id.file_name)[0] or "application/octet-stream"   # guess_type returns a tuple
        else:
            mime_type = "application/octet-stream"
            file_name = f"{secrets.token_hex(2)}.unknown"

    headers = {
        "Content-Type": f"{mime_type}",
        "Content-Length": str(req_length),
        "Content-Disposition": _disposition(file_name),
        "Accept-Ranges": "bytes",
        # the link carries the file's own hash, so the bytes behind it never change: let browsers keep them
        "Cache-Control": "public, max-age=86400",
    }
    if range_header:
        headers["Content-Range"] = f"bytes {from_bytes}-{until_bytes}/{file_size}"
    if request.method == "HEAD":
        return web.Response(status=206 if range_header else 200, headers=headers)

    resp = web.StreamResponse(status=206 if range_header else 200, headers=headers)
    await resp.prepare(request)
    try:
        async for chunk in tg_connect.yield_range(file_id, index, from_bytes, until_bytes, msg_id=id):
            if chunk:
                await resp.write(chunk)
        await resp.write_eof()
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        pass
    except Exception as e:
        logging.warning("Stream/download interrupted for msg %s: %s", id, e)
    return resp


async def web_server():
    app = web.Application(client_max_size=30000000)
    app.add_routes(routes)
    return app
