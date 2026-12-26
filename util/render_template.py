#Thanks @DeletedFromEarth for helping in this journey 

import jinja2
from info import *
from ftmbotzx_botz import ftmbotzxBot
from util.human_readable import humanbytes
from util.file_properties import get_file_ids_cached
from server.exceptions import InvalidHash
import urllib.parse
import logging
import asyncio
import mimetypes
import os
import re


_templates = {}            # path -> (mtime, compiled template): no disk read + compile on every page view
_POSTER_WAIT = 2.5         # seconds the page waits for TMDB artwork before it is shown without it


def _template(path):
    mtime = os.path.getmtime(path)
    hit = _templates.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    with open(path, encoding="utf-8") as f:
        template = jinja2.Template(f.read(), autoescape=True)
    _templates[path] = (mtime, template)
    return template


async def render_page(id, secure_hash, src=None):
    file_data = await get_file_ids_cached(ftmbotzxBot, int(LOG_CHANNEL), int(id))
    if file_data.unique_id[:6] != secure_hash:
        logging.debug(f"link hash: {secure_hash} - {file_data.unique_id[:6]}")
        logging.debug(f"Invalid hash for message with - ID {id}")
        raise InvalidHash

    raw_name = file_data.file_name or "file"
    quoted = urllib.parse.quote_plus(raw_name)
    src = urllib.parse.urljoin(URL, f"{id}/{quoted}?hash={secure_hash}")

    tag = (file_data.mime_type or "").split("/")[0].strip()
    if not tag:
        tag = (mimetypes.guess_type(raw_name)[0] or "").split("/")[0]
    file_size = humanbytes(file_data.file_size)
    template_file = "template/req.html" if tag in ["video", "audio"] else "template/dl.html"

    file_name = raw_name.replace("_", " ")
    meta = {}
    if tag == "video":
        try:      # artwork is a bonus: a slow TMDB must never hold the player back
            meta = await asyncio.wait_for(_poster_meta(id, raw_name), timeout=_POSTER_WAIT)
        except asyncio.TimeoutError:
            logging.info("poster lookup skipped (slow) for %s", id)

    aac_url = urllib.parse.urljoin(URL, f"aac/{id}/{quoted}?hash={secure_hash}")
    probe_url = urllib.parse.urljoin(URL, f"probe/{id}/{quoted}?hash={secure_hash}")
    # file names that normally carry audio a browser cannot decode (E-AC-3/DDP, AC-3, DTS, TrueHD, Atmos)
    audio_hint = bool(re.search(r"(?i)(ddp|dd\+|eac3|e-ac-3|\bdd[\s._-]?[257]|\bac3\b|dts|truehd|atmos)", raw_name))

    return _template(template_file).render(
        aac_enabled=bool(AAC_MODE) and tag == "video",
        aac_url=aac_url,
        probe_url=probe_url,
        audio_hint=audio_hint,
        file_name=file_name,
        file_url=src,
        file_size=file_size,
        file_unique_id=file_data.unique_id,
        poster=meta.get("poster"),
        backdrop=meta.get("backdrop"),
        movie_title=meta.get("title") or file_name,
        movie_year=meta.get("year"),
        movie_rating=meta.get("rating"),
        movie_overview=meta.get("overview"),
    )


async def _poster_meta(msg_id, raw_name):
    """TMDB artwork for the watch page: from the API collection (stream_msg_id), else a live TMDB match."""
    try:
        from database.api_db import api_db
        m = await api_db.movies.find_one({"stream_msg_id": int(msg_id)})
        if m and m.get("poster"):
            return {"poster": m["poster"], "backdrop": m.get("backdrop"), "title": m.get("name"),
                    "year": m.get("year"), "rating": m.get("rating"), "overview": m.get("overview")}
        from util.movie_display import clean_title
        from util.tmdb_meta import get_meta
        title, year = clean_title(raw_name or "")
        meta = await get_meta(title, year, raw_name)
        if meta:
            return {"poster": meta.get("poster"), "backdrop": meta.get("backdrop"), "title": meta.get("tmdb_title"),
                    "year": meta.get("tmdb_year"), "rating": meta.get("rating"), "overview": meta.get("overview")}
    except Exception as e:
        logging.warning("poster lookup failed: %s", e)
    return {}
