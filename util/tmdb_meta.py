"""TMDB metadata for the Movie API (poster, backdrop, rating, canonical name/year/id).

Results are cached in RAM and in MongoDB (`tmdb_cache`) so the same title is never looked up twice,
and a miss is remembered for a while so TMDB is not hammered for names it cannot match.
"""
import asyncio
import logging
import time

from database.config_db import mdb

logger = logging.getLogger(__name__)

_col = mdb.db['tmdb_cache']
_ram = {}                       # key -> (expires_monotonic, data|None)
_locks = {}
_sem = asyncio.Semaphore(4)     # polite concurrency towards TMDB
MISS_TTL = 6 * 3600             # retry unmatched titles after 6h
RAM_TTL = 3600


def _key(title, year):
    return f"{(title or '').casefold().strip()}|{year or ''}"


def _public(d):
    return {k: d.get(k) for k in ('tmdb_id', 'media_type', 'tmdb_title', 'tmdb_year', 'poster', 'backdrop',
                                  'rating', 'votes', 'overview', 'genre_ids', 'original_language',
                                  'origin_country') if d.get(k) not in (None, '')}


async def get_meta(title, year=None, filename=None, force=False):
    """-> dict(tmdb_id, tmdb_title, tmdb_year, poster, backdrop, rating, votes, overview) or None."""
    from info import TMDB_API_KEY
    if not title or not TMDB_API_KEY:
        return None
    from utils import get_tmdb_poster
    key = _key(title, year)
    if force:   # admin re-match: forget any cached result (including a remembered miss) for this title
        _ram.pop(key, None)
        await _col.delete_one({'_id': key})
    hit = _ram.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        hit = _ram.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        doc = await _col.find_one({'_id': key})
        if doc:
            if doc.get('miss'):
                if time.time() - doc.get('ts', 0) < MISS_TTL:
                    _ram[key] = (time.monotonic() + RAM_TTL, None)
                    return None
            else:
                data = _public(doc)
                _ram[key] = (time.monotonic() + RAM_TTL, data)
                return data
        async with _sem:
            movie = await get_tmdb_poster(f"{title} {year}" if year else title, filename or title)
        if not movie or not movie.get('tmdb_id'):
            await _col.update_one({'_id': key}, {'$set': {'miss': True, 'ts': time.time()}}, upsert=True)
            _ram[key] = (time.monotonic() + RAM_TTL, None)
            return None
        data = {
            'tmdb_id': movie['tmdb_id'], 'media_type': movie.get('media_type'),
            'tmdb_title': movie.get('title'),
            'tmdb_year': int(movie['year']) if str(movie.get('year') or '').isdigit() else None,
            'poster': movie.get('poster'), 'backdrop': movie.get('backdrop'),
            'rating': movie.get('rating'), 'votes': movie.get('votes'),
            'overview': (movie.get('overview') or '')[:600],
            'genre_ids': movie.get('genre_ids') or [],
            'original_language': movie.get('original_language'),
            'origin_country': movie.get('origin_country') or [],
        }
        await _col.update_one({'_id': key}, {'$set': {**data, 'miss': False, 'ts': time.time()}}, upsert=True)
        data = _public(data)
        _ram[key] = (time.monotonic() + RAM_TTL, data)
        if len(_ram) > 20000:
            _ram.clear()
        return data


async def get_facts(media_type, tmdb_id):
    """Genre ids / original language / origin country of one TMDB title (for the anime / cartoon / kdrama
    category of movies that were matched before those facts were stored). Cached.
    -> dict | False (TMDB has no such title) | None (TMDB unreachable right now, ask again later)."""
    from info import TMDB_API_KEY
    if not tmdb_id or not TMDB_API_KEY:
        return None
    media_type = 'tv' if media_type == 'tv' else 'movie'
    key = f'id:{media_type}:{tmdb_id}'
    hit = _ram.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    doc = await _col.find_one({'_id': key})
    if doc and (not doc.get('miss') or time.time() - doc.get('ts', 0) < MISS_TTL):
        data = False if doc.get('miss') else {k: doc.get(k) for k in ('genre_ids', 'original_language', 'origin_country')}
        _ram[key] = (time.monotonic() + RAM_TTL, data)
        return data
    import aiohttp
    data = None
    try:
        async with _sem:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
                async with session.get(f'https://api.themoviedb.org/3/{media_type}/{tmdb_id}',
                                       params={'api_key': TMDB_API_KEY}) as resp:
                    if resp.status == 200:
                        j = await resp.json()
                        data = {'genre_ids': [g.get('id') for g in j.get('genres') or [] if g.get('id')],
                                'original_language': j.get('original_language'),
                                'origin_country': j.get('origin_country') or [c.get('iso_3166_1') for c in
                                                                              j.get('production_countries') or []]}
                    elif resp.status != 404:
                        return None                 # TMDB busy / limited: try again later, remember nothing
    except Exception as e:
        logger.warning('TMDB facts failed for %s: %s', key, e)
        return None
    await _col.update_one({'_id': key}, {'$set': {**(data or {}), 'miss': data is None, 'ts': time.time()}}, upsert=True)
    data = data or False                        # False = TMDB does not know this id (final), None = try again later
    _ram[key] = (time.monotonic() + RAM_TTL, data)
    return data

# ------------------------------------------------------------- spelling autocorrect
_suggest_ram = {}       # norm_query -> (expires_monotonic, corrected_title|None)
_SUGGEST_TTL = 6 * 3600
_SUGGEST_TIMEOUT = 5.0


def _clean_suggest_query(raw: str) -> str:
    import re
    q = re.sub(r'[^\w\s]+', ' ', (raw or '').strip())
    return ' '.join(q.split())[:80]


async def suggest_title(raw_query: str):
    """Return a TMDB-corrected movie/TV title for a misspelled user query, or None.
    Uses fast RAM cache (6h) + short 5s timeout so search never stalls."""
    from info import TMDB_API_KEY
    if not TMDB_API_KEY:
        return None
    q = _clean_suggest_query(raw_query)
    if len(q) < 2:
        return None
    k = q.casefold()
    hit = _suggest_ram.get(k)
    now = time.monotonic()
    if hit and hit[0] > now:
        return hit[1]

    import aiohttp
    best = None
    try:
        async with _sem:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_SUGGEST_TIMEOUT)) as session:
                async with session.get(
                    'https://api.themoviedb.org/3/search/multi',
                    params={'api_key': TMDB_API_KEY, 'query': q, 'include_adult': 'false', 'language': 'en-US'},
                ) as resp:
                    if resp.status == 200:
                        j = await resp.json()
                        results = [r for r in (j.get('results') or []) if r.get('media_type') in ('movie', 'tv')]
                        if results:
                            top = results[0]
                            title = (top.get('title') or top.get('name') or '').strip()
                            if title and title.casefold() != k:
                                best = title
    except Exception as e:
        logger.debug('TMDB suggest_title failed for %r: %s', q, e)
        return None

    if len(_suggest_ram) > 10000:
        _suggest_ram.clear()
    _suggest_ram[k] = (now + _SUGGEST_TTL, best)
    return best

