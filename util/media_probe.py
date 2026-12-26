"""What is inside a video (codecs, audio tracks, length) + the ffmpeg command for the sound fix.

Only ffmpeg is needed (no ffprobe): `ffmpeg -i <url>` prints the stream list and stops. When the server has no
ffmpeg installed, the copy shipped by the `imageio-ffmpeg` pip package is used, so the sound fix also works on
hosts where you cannot install system packages.
"""
import asyncio
import logging
import os
import re
import shutil
import time

logger = logging.getLogger(__name__)

# Audio every normal browser can play inside the <video> tag. Everything else (E-AC-3/DDP, AC-3, DTS,
# TrueHD, MP2 ...) plays as a silent video.
BROWSER_AUDIO = {'aac', 'mp3', 'opus', 'vorbis', 'flac'}
# Containers the <video> tag opens everywhere. MKV works only in Chrome-based browsers.
BROWSER_CONTAINERS = {'mp4', 'm4v', 'webm', 'mov'}

LANG_NAMES = {
    'hin': 'Hindi', 'hi': 'Hindi', 'eng': 'English', 'en': 'English', 'jpn': 'Japanese', 'ja': 'Japanese',
    'kor': 'Korean', 'ko': 'Korean', 'tam': 'Tamil', 'ta': 'Tamil', 'tel': 'Telugu', 'te': 'Telugu',
    'mal': 'Malayalam', 'ml': 'Malayalam', 'kan': 'Kannada', 'kn': 'Kannada', 'ben': 'Bengali', 'bn': 'Bengali',
    'mar': 'Marathi', 'mr': 'Marathi', 'pan': 'Punjabi', 'pa': 'Punjabi', 'guj': 'Gujarati', 'gu': 'Gujarati',
    'urd': 'Urdu', 'ur': 'Urdu', 'spa': 'Spanish', 'es': 'Spanish', 'fre': 'French', 'fra': 'French',
    'fr': 'French', 'ger': 'German', 'deu': 'German', 'de': 'German', 'chi': 'Chinese', 'zho': 'Chinese',
    'zh': 'Chinese', 'tha': 'Thai', 'th': 'Thai', 'ara': 'Arabic', 'ar': 'Arabic', 'rus': 'Russian',
    'ru': 'Russian', 'por': 'Portuguese', 'pt': 'Portuguese', 'ita': 'Italian', 'it': 'Italian',
    'tur': 'Turkish', 'tr': 'Turkish', 'bho': 'Bhojpuri',
}
CODEC_NAMES = {'eac3': 'DDP', 'ac3': 'DD', 'dts': 'DTS', 'truehd': 'TrueHD', 'aac': 'AAC', 'mp3': 'MP3',
               'opus': 'Opus', 'vorbis': 'Vorbis', 'flac': 'FLAC', 'mp2': 'MP2'}

_STREAM = re.compile(r'Stream #\d+:(\d+)(?:\[[^\]]*\])?(?:\((\w+)\))?: (Video|Audio|Subtitle): ([\w-]+)(.*)')
_DURATION = re.compile(r'Duration: (\d+):(\d\d):(\d\d(?:\.\d+)?)')
_TITLE = re.compile(r'^\s+title\s*:\s*(.+?)\s*$', re.I)
_CHANNELS = re.compile(r'Hz, ([^,]+)')
_SIZE = re.compile(r'(?<![\dx])(\d{3,5})x(\d{3,5})(?![\dx])')

_ffmpeg_path = None


def ffmpeg_path():
    """Path of a usable ffmpeg, or None. System ffmpeg first, then the one inside imageio-ffmpeg."""
    global _ffmpeg_path
    if _ffmpeg_path and os.path.exists(_ffmpeg_path):
        return _ffmpeg_path
    found = shutil.which('ffmpeg')
    if not found:
        try:
            import imageio_ffmpeg
            found = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            found = None
    _ffmpeg_path = found
    return found


def parse_ffmpeg_info(text):
    """Text printed by `ffmpeg -i` -> {'duration', 'video', 'audio': [...]} (pure, testable)."""
    info = {'duration': 0.0, 'video': None, 'audio': []}
    m = _DURATION.search(text or '')
    if m:
        info['duration'] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 2)
    current = None
    for line in (text or '').splitlines():
        s = _STREAM.search(line)
        if s:
            current = None
            lang, kind, codec, rest = (s.group(2) or '').lower(), s.group(3), s.group(4).lower(), s.group(5)
            if kind == 'Video':
                if 'attached pic' in rest or info['video']:
                    continue                                    # cover art / extra angles are not the film
                size = _SIZE.search(rest)
                info['video'] = {'codec': codec, 'width': int(size.group(1)) if size else None,
                                 'height': int(size.group(2)) if size else None}
            elif kind == 'Audio':
                ch = _CHANNELS.search(rest)
                current = {'index': len(info['audio']), 'codec': codec, 'lang': '' if lang == 'und' else lang,
                           'language': LANG_NAMES.get(lang, ''), 'title': '',
                           'channels': ch.group(1).split('(')[0].strip() if ch else '',
                           'default': '(default)' in rest, 'browser_ok': codec in BROWSER_AUDIO}
                info['audio'].append(current)
            continue
        t = _TITLE.match(line)
        if t and current is not None and not current['title']:
            current['title'] = t.group(1)[:60]
    for a in info['audio']:
        what = a['language'] or a['title'] or f"Track {a['index'] + 1}"
        extra = ' '.join(x for x in (CODEC_NAMES.get(a['codec'], a['codec'].upper()), a['channels']) if x)
        a['label'] = f"{what} ({extra})" if extra else what
    return info


def needs_sound_fix(info):
    """True when a browser would play this file without sound (first audio track is DDP / AC3 / DTS ...)."""
    audio = info.get('audio') or []
    return bool(audio) and not audio[0]['browser_ok']


def container_of(file_name):
    return os.path.splitext(file_name or '')[1].lstrip('.').lower()


def build_probe_cmd(src, exe='ffmpeg'):
    return [exe, '-nostdin', '-hide_banner', '-analyzeduration', '1500000', '-probesize', '1500000', '-i', src]


def build_aac_cmd(src, audio=0, start=0, bitrate='192k', exe='ffmpeg', video_codec=None):
    """Video is copied untouched, only the chosen audio track becomes stereo AAC (fragmented MP4 on stdout)."""
    cmd = [exe, '-nostdin', '-hide_banner', '-loglevel', 'error',
           '-reconnect', '1', '-reconnect_streamed', '1', '-reconnect_delay_max', '5', '-fflags', '+genpts+discardcorrupt']
    if start > 0:
        cmd += ['-ss', str(int(start))]
    cmd += ['-i', src,
            '-map', '0:v:0', '-map', f'0:a:{int(audio)}',
            '-c:v', 'copy']
    if video_codec in ('hevc', 'h265'):
        cmd += ['-tag:v', 'hvc1']                 # without this tag Safari / iPhone refuse HEVC in MP4
    cmd += ['-c:a', 'aac', '-b:a', bitrate, '-ac', '2', '-af', 'aresample=async=1:first_pts=0',
            '-sn', '-dn', '-map_metadata', '-1', '-max_muxing_queue_size', '2048',
            '-flush_packets', '1', '-movflags', 'frag_keyframe+empty_moov+default_base_moof',
            '-f', 'mp4', 'pipe:1']
    return cmd


# ------------------------------------------------------------------ cached probe
_cache = {}                 # key -> (expires, info)
_locks = {}
_PROBE_TTL = 6 * 3600
_FAIL_TTL = 120
_sem = None


async def probe(key, src, timeout=30):
    """-> parsed info dict (with 'ok': bool). Cached, and only one probe per file runs at a time."""
    global _sem
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    exe = ffmpeg_path()
    if not exe:
        return {'ok': False, 'error': 'no_ffmpeg', 'duration': 0.0, 'video': None, 'audio': []}
    if _sem is None:
        _sem = asyncio.Semaphore(4)
    lock = _locks.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            hit = _cache.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
            async with _sem:
                proc = await asyncio.create_subprocess_exec(
                    *build_probe_cmd(src, exe), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                try:
                    _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                except asyncio.TimeoutError:
                    err = b''
                finally:
                    if proc.returncode is None:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                        await proc.wait()
            info = parse_ffmpeg_info(err.decode('utf-8', 'ignore'))
            info['ok'] = bool(info['video'] or info['audio'])
            if not info['ok']:
                info['error'] = 'unreadable'
                logger.warning('media check failed for %s: %s', key, err.decode('utf-8', 'ignore').strip()[-400:])
            if len(_cache) > 3000:
                _cache.clear()
            _cache[key] = (time.monotonic() + (_PROBE_TTL if info['ok'] else _FAIL_TTL), info)
            return info
    finally:
        if not lock.locked():
            _locks.pop(key, None)
