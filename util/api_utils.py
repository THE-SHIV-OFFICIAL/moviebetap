"""Pure helpers for the Movie API (no database / network imports, easy to test)."""
import base64
import hashlib
import hmac
import os
import re
import secrets
import string
from util.movie_display import clean_title, YEAR, LANGUAGES, QUALITIES


def movie_id_for(file_id: str) -> str:
    """Short, stable public id for a Telegram file (the raw file_id is never exposed)."""
    return hashlib.sha1(str(file_id).encode()).hexdigest()[:16]


KEY_PREFIX, KEY_SUFFIX = 'SHIV', 'MOVIE'
KEY_BODY_LEN = 15
KEY_ALPHABET = string.digits + '-_'                      # 15 random chars: digits plus - and _
KEY_RE_STRICT = re.compile(r'^SHIV[0-9_-]{15}MOVIE$')
# Older long formats (SHIV + 32 letters/digits + MOVIE|beta) keep working unless API_ACCEPT_LEGACY_KEYS=false
KEY_RE_LEGACY = re.compile(r'^SHIV[A-Za-z0-9]{32}(?:MOVIE|beta)$')


def generate_key() -> str:
    """SHIV + 15 random chars (digits, '-' , '_'; CSPRNG) + MOVIE  ->  e.g. SHIV482-193_7405261MOVIE (24 chars)"""
    return KEY_PREFIX + ''.join(secrets.choice(KEY_ALPHABET) for _ in range(KEY_BODY_LEN)) + KEY_SUFFIX


def key_hint(raw_key: str) -> str:
    """Last 4 random chars of the key body - safe to show in the bot."""
    body = raw_key[len(KEY_PREFIX):]
    for suf in (KEY_SUFFIX, 'beta'):
        if body.endswith(suf):
            body = body[:-len(suf)]
            break
    return body[-4:]


def key_format_ok(raw_key, accept_legacy=True) -> bool:
    """Cheap shape check done BEFORE any DB call (bad keys never reach the database)."""
    if not raw_key or len(raw_key) > 64:
        return False
    if KEY_RE_STRICT.match(raw_key):
        return True
    return bool(accept_legacy and KEY_RE_LEGACY.match(raw_key))


def _stream(secret: bytes, nonce: bytes, n: int) -> bytes:
    out, i = b'', 0
    while len(out) < n:
        out += hmac.new(secret, nonce + i.to_bytes(4, 'big'), hashlib.sha256).digest()
        i += 1
    return out[:n]


def encrypt_key(raw_key: str, secret: str) -> str:
    """Reversible (so the owner's bot can show the key again on renew/buy). Encrypt-then-MAC, stdlib only.
    The database never holds the key in clear text; set API_KEY_SECRET in env (falls back to BOT_TOKEN)."""
    k = hashlib.sha256(('apikey|' + secret).encode()).digest()
    nonce, data = os.urandom(12), raw_key.encode()
    ct = bytes(a ^ b for a, b in zip(data, _stream(k, nonce, len(data))))
    tag = hmac.new(k, nonce + ct, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + ct + tag).decode()


def decrypt_key(token, secret: str):
    """-> raw key or None (missing / tampered / wrong secret)."""
    try:
        k = hashlib.sha256(('apikey|' + secret).encode()).digest()
        blob = base64.urlsafe_b64decode(token)
        nonce, ct, tag = blob[:12], blob[12:-16], blob[-16:]
        if not hmac.compare_digest(tag, hmac.new(k, nonce + ct, hashlib.sha256).digest()[:16]):
            return None
        return bytes(a ^ b for a, b in zip(ct, _stream(k, nonce, len(ct)))).decode()
    except Exception:
        return None


def hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def parse_movie(file_name, caption=None):
    """file name / caption -> (name, year|None, quality, [languages])"""
    file_name = re.sub(r'[\s._-]+(?:mkv|mp4|avi|webm|mov|m4v|flv|ts)$', '', file_name or '', flags=re.I)
    caption = re.sub(r'<[^>]+>', ' ', caption or '')
    head = _title_before_episode(file_name)
    if head:      # series: everything after 'S01E05' / '- 1071' is release noise (KOREAN, Dual Audio, DDP5.1 ...)
        name, year = clean_title(head, f'{file_name} {caption}')
    else:
        name, year = clean_title(strip_episode(file_name), caption)
    name = strip_episode(name)
    if not name:
        name = ' '.join(re.sub(r'[._\-+]', ' ', file_name).split()) or 'Unknown'
    label = f'{file_name} {caption}'
    qualities = [q for q in QUALITIES if re.search(r'(?<!\w)' + q + r'(?!\w)', label, re.I)]
    if re.search(r'(?<!\w)(?:4k|uhd)(?!\w)', label, re.I) and '2160p' not in qualities:
        qualities.append('2160p')
    languages = [l for l in LANGUAGES if re.search(r'(?<!\w)' + l + r'(?!\w)', label, re.I)]
    quality = qualities[-1] if qualities else None
    return name.strip(), year, quality, languages


def human_size(num) -> str:
    num = float(num or 0)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if num < 1024 or unit == 'GB':
            return f'{num:.2f} {unit}' if unit != 'B' else f'{int(num)} B'
        num /= 1024


def name_tokens(name):
    """Lower-case words of a title (used for the indexed, prefix-based search)."""
    return sorted(set(re.findall(r'[^\W_]+', (name or '').casefold())))[:30]


def dedupe_key(name, year, quality, file_size, tmdb_id=None, season=None, episode=None) -> str:
    """Same title + year + quality + season/episode + exact byte size == the same file."""
    base = f'tmdb:{tmdb_id}' if tmdb_id else f'name:{(name or "").casefold()}'
    ep = f'|s{season}e{episode}' if (season or episode) else ''
    return hashlib.sha1(f'{base}|{year or ""}|{quality or ""}|{int(file_size or 0)}{ep}'.encode()).hexdigest()[:20]


# ------------------------------------------------------------ season / episode
# Bump when the parsing rules change: docs with an older value are "legacy" and get re-parsed in background.
PARSE_VER = 4
_B = r'(?<![a-z0-9])'
_A = r'(?![a-z0-9])'
_EP_PATTERNS = [
    # S01E01, S1E1, S01.E01, S01 EP01, S01-E01-E03 / S01E01-03 (range)
    re.compile(_B + r's(?:eason)?[\s._-]*(\d{1,2})[\s._-]*e(?:p(?:isode)?)?[\s._-]*(\d{1,3})'
               r'(?:(?:[\s._]*(?:-|to|&)[\s._]*(?:ep?)?|[\s._-]*ep?)[\s._]*(\d{1,3}))*' + _A, re.I),
    # Season 1 Episode 1 / Season 01 Ep 01
    re.compile(_B + r'season[\s._-]*(\d{1,2})[\s._,-]*(?:episode|ep|e)[\s._-]*(\d{1,3})' + _A, re.I),
    # 1x01
    re.compile(_B + r'(\d{1,2})x(\d{2,3})' + _A, re.I),
]
_SEASON_ONLY = re.compile(_B + r'(?:s(\d{1,2})|season[\s._-]*(\d{1,2}))' + _A, re.I)
# E01-E03 / EP01-03 / E01 to E03 / E01E02E03 (no season number)
_EP_RANGE = re.compile(_B + r'e(?:p(?:isode)?)?[\s._-]*(\d{1,3})(?:(?:[\s._]*(?:-|to|&)[\s._]*(?:ep?)?|[\s._-]*ep?)[\s._]*(\d{1,3}))+' + _A, re.I)
_COMBINED = re.compile(_B + r'(?:combined|complete|all[\s._-]*episodes?|full[\s._-]*season|season[\s._-]*pack|'
                       r'ep(?:isode)?s?[\s._-]*all)' + _A, re.I)
_EP_ONLY = re.compile(_B + r'(?:ep|episode|e)[\s._-]*(\d{1,4})' + _A, re.I)
# Anime / cartoon numbering
#   'Jujutsu Kaisen 2nd Season - 05', 'One Punch Man 2nd Season 03'  -> season 2, episode 5 / 3
_ORD_SEASON_EP = re.compile(_B + r'(\d{1,2})(?:st|nd|rd|th)[\s._-]*season[\s._-]*(?:ep?(?:isode)?[\s._-]*)?(\d{1,4})(?![\dp])' + _A, re.I)
_ORD_SEASON = re.compile(_B + r'(\d{1,2})(?:st|nd|rd|th)[\s._-]*season' + _A, re.I)
#   '[SubsPlease] One Piece - 1071 (1080p)', 'Naruto Shippuden - 045 [720p]', 'Bleach - 366v2'
_DASH_EP = re.compile(r'(?<=[\s._])-[\s._]+(\d{1,4})(?:v\d)?(?=$|[\s._]*(?:$|[\[({]|[\s._]))', re.I)
_GROUP_TAG = re.compile(r'^\s*\[[^\]]+\]')
MAX_EPISODE = 1899          # long-running anime (One Piece is past 1000); 1900+ is a year, not an episode


def _dash_episode(text):
    """'Title - 045' (anime release style) -> regex match or None. A plain number after a dash is only an
    episode when the name looks like a release ('[Group] ...') or has 2+ digits and no year in it,
    so 'John Wick - 4 (2023)' stays a movie."""
    text = text or ''
    for m in _DASH_EP.finditer(text):
        digits = m.group(1)
        number = int(digits)
        if not 0 < number <= MAX_EPISODE:
            continue
        if _GROUP_TAG.match(text) or (len(digits) >= 2 and not YEAR.search(text)):
            return m
    return None


def _title_before_episode(file_name):
    """Text in front of the first season/episode marker ('' when the marker comes first or there is none)."""
    text = file_name or ''
    starts = [m.start() for m in (rx.search(text) for rx in _EP_PATTERNS + [_ORD_SEASON_EP, _ORD_SEASON, _EP_RANGE,
                                                                             _SEASON_ONLY, _EP_ONLY]) if m]
    dash = _dash_episode(text)
    if dash:
        starts.append(dash.start())
    if not starts:
        return ''
    head = text[:min(starts)]
    return head if re.sub(r'\[[^\]]*\]|[\W_]+', '', head) else ''


def _parse_one(text):
    """-> (season, episode, episode_end) from one string (any part may be None)."""
    text = re.sub(r'<[^>]+>', ' ', text or '')
    raw_text = text
    text = re.sub(r'[\[\](){}]', ' ', text)
    om = _ORD_SEASON_EP.search(text)
    if om and 0 < int(om.group(1)) <= 99 and 0 < int(om.group(2)) <= MAX_EPISODE:
        return int(om.group(1)), int(om.group(2)), None
    for i, rx in enumerate(_EP_PATTERNS):
        m = rx.search(text)
        if m:
            s, e = int(m.group(1)), int(m.group(2))
            end = int(m.group(3)) if i == 0 and m.group(3) else None
            if end is not None and not (e < end <= e + 50):
                end = None
            if 0 < s <= 99 and 0 < e <= 999:
                return s, e, end
    rm = _EP_RANGE.search(text)
    if rm:
        nums = [int(n) for n in re.findall(r'\d{1,3}', rm.group(0))]
        if len(nums) >= 2 and 0 < nums[0] < nums[-1] <= nums[0] + 50:
            sm = _SEASON_ONLY.search(text)
            season = int(sm.group(1) or sm.group(2)) if sm else None
            return season, nums[0], nums[-1]
    sm = _SEASON_ONLY.search(text)
    season = int(sm.group(1) or sm.group(2)) if sm else None
    if season is not None and not 0 < season <= 99:
        season = None
    om = _ORD_SEASON.search(text)
    if om and 0 < int(om.group(1)) <= 99:
        season = int(om.group(1))           # '2nd Season' beats a stray 'Season 05' reading
    em = _EP_ONLY.search(text)
    episode = int(em.group(1)) if em else None
    if episode is not None and not 0 < episode <= MAX_EPISODE:
        episode = None
    if episode is None:
        dm = _dash_episode(raw_text)
        if dm:
            episode = int(dm.group(1))
    return season, episode, None


def strip_episode(text):
    """Remove S01E01 / Season 1 Episode 2 / EP05 / 'complete' markers from a title."""
    text = text or ''
    dash = _dash_episode(text)
    if dash:
        text = text[:dash.start()] + ' ' + text[dash.end():]
    for rx in _EP_PATTERNS + [_ORD_SEASON_EP, _ORD_SEASON, _EP_RANGE, _SEASON_ONLY, _EP_ONLY]:
        text = rx.sub(' ', text)
    text = re.sub(_B + r'(?:complete|combined|all[\s._-]*episodes?|full[\s._-]*season|season[\s._-]*pack|web[\s._-]*series)' + _A, ' ', text, flags=re.I)
    return ' '.join(text.split())


def parse_episode(file_name, caption=None):
    """Read season/episode from file name AND caption and cross-verify them.
    The file name wins on a conflict (captions are often copy-pasted); `ep_verified` says whether both agree
    (or only one source had the info)."""
    fs, fe, fend = _parse_one(file_name)
    cs, ce, cend = _parse_one(caption)
    season = fs if fs is not None else cs
    episode = fe if fe is not None else ce
    end = fend if fend is not None else cend
    if season is None and episode is not None:
        season = 1          # "Ep 05" with no season number == season 1
    conflict = (fs is not None and cs is not None and fs != cs) or (fe is not None and ce is not None and fe != ce)
    # Combined file: one video holding several episodes (E01-E03) or the whole season ('Complete' / 'Combined')
    keyword = bool(_COMBINED.search(re.sub(r'<[^>]+>', ' ', f'{file_name or ""} {caption or ""}')))
    if end is not None and episode is not None:
        episodes = list(range(episode, end + 1))
    elif episode is not None:
        episodes = [episode]
    else:
        episodes = []
    combined = len(episodes) > 1 or (season is not None and episode is None and keyword)
    return {'season': season, 'episode': episode, 'episode_end': end, 'ep_verified': not conflict,
            'combined': combined, 'episodes': episodes, 'all_episodes': combined and not episodes}


def episode_tag(season, episode, episode_end=None, all_episodes=False):
    """S01E01 / S01E01-E03 (combined) / S01 Combined (whole season in one file) / S01 / '' for movies."""
    if season is None and episode is None:
        return ''
    tag = f'S{int(season or 1):02d}'
    if all_episodes and episode is None:
        return tag + ' Combined'
    if episode is not None:
        tag += f'E{int(episode):02d}'
        if episode_end:
            tag += f'-E{int(episode_end):02d}'
    return tag


def episode_label(season, episode, episode_end=None, all_episodes=False):
    """'Season 1 Episode 1' / 'Season 1 Episode 1-3 (Combined, 3 episodes in one video)' /
    'Season 1 (Combined, all episodes in one video)' / 'Season 1'."""
    if season is None and episode is None:
        return None
    out = f'Season {int(season or 1)}'
    if episode is not None:
        out += f' Episode {int(episode)}'
        if episode_end:
            out += f'-{int(episode_end)} (Combined, {int(episode_end) - int(episode) + 1} episodes in one video)'
    elif all_episodes:
        out += ' (Combined, all episodes in one video)'
    return out


# ------------------------------------------------------------ category (movie / series / anime / cartoon / kdrama)
CATEGORIES = ('movie', 'series', 'anime', 'cartoon', 'kdrama')
_CATEGORY_ALIASES = {'movies': 'movie', 'film': 'movie', 'films': 'movie', 'tv': 'series', 'show': 'series',
                     'shows': 'series', 'webseries': 'series', 'web-series': 'series', 'animes': 'anime',
                     'cartoons': 'cartoon', 'animation': 'cartoon', 'k-drama': 'kdrama', 'kdramas': 'kdrama',
                     'korean': 'kdrama', 'drama': 'kdrama'}
_ANIME_HINT = re.compile(r'(?i)(?<![a-z])(?:anime|subsplease|erai[\s._-]?raws|horriblesubs|crunchyroll|animekaizoku|'
                         r'judas|anime[\s._-]?time|ember|yameii)(?![a-z])')
_CARTOON_HINT = re.compile(r'(?i)(?<![a-z])(?:cartoons?|animated)(?![a-z])')
_KDRAMA_HINT = re.compile(r'(?i)(?<![a-z])(?:k[\s._-]?drama|korean[\s._-]?drama)(?![a-z])')
TMDB_ANIMATION = 16


def normalize_category(value):
    """'Anime' / 'k-drama' / 'cartoons' -> canonical category, or None when it is not one."""
    value = (value or '').strip().lower()
    value = _CATEGORY_ALIASES.get(value, value)
    return value if value in CATEGORIES else None


def guess_category(file_name=None, caption=None, languages=(), is_series=False, genre_ids=None,
                   original_language=None, origin_country=None, media_type=None):
    """TMDB facts decide when we have them (Animation genre + Japan = anime, other animation = cartoon,
    Korean TV = kdrama); otherwise the file name / caption / audio languages give the best guess."""
    series = bool(is_series) or media_type == 'tv'
    if genre_ids is not None or original_language:
        lang = (original_language or '').lower()
        countries = [str(c).upper() for c in (origin_country or [])]
        if TMDB_ANIMATION in (genre_ids or []):
            return 'anime' if lang == 'ja' or 'JP' in countries else 'cartoon'
        if series and (lang == 'ko' or 'KR' in countries):
            return 'kdrama'
        return 'series' if series else 'movie'
    text = f'{file_name or ""} {caption or ""}'
    langs = {str(l).lower() for l in (languages or [])}
    if _ANIME_HINT.search(text) or (series and 'japanese' in langs) or (_GROUP_TAG.match(file_name or '') and _dash_episode(file_name)):
        return 'anime'
    if _CARTOON_HINT.search(text):
        return 'cartoon'
    if _KDRAMA_HINT.search(text) or (series and 'korean' in langs):
        return 'kdrama'
    return 'series' if series else 'movie'


def apply_title(doc, title, ep=None):
    """Set title + season/episode + the full display name (e.g. 'Mirzapur S01E01') on a doc, in place.
    `title` is the plain series/movie title (TMDB or parsed); `name` is what the API delivers everywhere."""
    title = ' '.join(str(title or '').split()) or 'Unknown'
    if ep is not None:
        doc['season'], doc['episode'] = ep.get('season'), ep.get('episode')
        doc['episode_end'] = ep.get('episode_end')
        doc['ep_verified'] = ep.get('ep_verified', True)
        doc['combined'] = ep.get('combined', False)
        doc['all_episodes'] = ep.get('all_episodes', False)
        doc['episodes'] = ep.get('episodes', [])
    tag = episode_tag(doc.get('season'), doc.get('episode'), doc.get('episode_end'), doc.get('all_episodes'))
    doc['title'] = title
    doc['name'] = f'{title} {tag}'.strip()
    doc['episode_tag'] = tag or None
    doc['episode_label'] = episode_label(doc.get('season'), doc.get('episode'), doc.get('episode_end'),
                                         doc.get('all_episodes'))
    doc['is_series'] = bool(tag)
    doc['name_lc'] = doc['name'].casefold()
    toks = set(name_tokens(title))
    if tag:
        s, e = doc.get('season'), doc.get('episode')
        toks.update({f's{s}', f's{int(s):02d}', tag.casefold().split('-')[0]})
        if doc.get('combined'):
            toks.update({'combined', 'complete'})
        for e in (doc.get('episodes') or ([e] if e is not None else [])):
            toks.update({f'e{e}', f'e{int(e):02d}', f'ep{e}', f'ep{int(e):02d}'})
    doc['tokens'] = sorted(toks)[:40]
    doc['parse_ver'] = PARSE_VER
    return doc


def movie_doc(file_id, file_name, caption, file_size, file_type, mime_type, unique_id=None):
    title, year, quality, languages = parse_movie(file_name, caption)
    ep = parse_episode(file_name, caption)
    doc = {
        'unique_id': unique_id or None,
        '_id': movie_id_for(file_id),
        'file_id': file_id,
        'year': year,
        'quality': quality,
        'languages': languages,
        'file_name': file_name,
        'file_size': int(file_size or 0),
        'file_type': file_type,
        'mime_type': mime_type,
    }
    apply_title(doc, title, ep)
    doc['category'] = guess_category(file_name, caption, languages, doc['is_series'])
    doc['dkey'] = dedupe_key(title, year, quality, file_size, season=ep['season'], episode=ep['episode'])
    return doc
