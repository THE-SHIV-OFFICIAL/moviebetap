"""Pure byte-range maths for Telegram streaming (no Telegram imports, easy to test).

Telegram's upload.GetFile rules: offset % 4096 == 0, limit % 4096 == 0, 1 MB % limit == 0 and one request may
not cross a 1 MB border. Every piece planned here starts on a multiple of its own size, so all rules hold.
"""
MAX_CHUNK = 1024 * 1024          # biggest piece Telegram gives in one request
FIRST_CHUNK = 128 * 1024         # small first piece -> the first bytes reach the player much sooner


def plan_chunks(start, end, first=FIRST_CHUNK, biggest=MAX_CHUNK):
    """Yield (offset, limit) pieces covering the bytes start..end (inclusive).
    The first piece is small (fast start), the next ones grow 128K -> 256K -> 512K -> 1 MB."""
    offset = start - (start % first)
    limit = first
    while offset <= end:
        yield offset, limit
        offset += limit
        limit = first
        while limit < biggest and offset % (limit * 2) == 0:
            limit *= 2


def parse_range(header, file_size):
    """'bytes=a-b' | 'bytes=a-' | 'bytes=-n' | '' -> (from, until) inclusive, or None when it cannot be served."""
    if file_size <= 0:
        return None
    if not header:
        return 0, file_size - 1
    try:
        unit, _, spec = header.partition('=')
        if unit.strip().lower() != 'bytes':
            return None
        first, _, last = spec.split(',')[0].strip().partition('-')
        if first == '':                         # last N bytes
            n = int(last)
            if n <= 0:
                return None
            return max(file_size - n, 0), file_size - 1
        start = int(first)
        until = int(last) if last != '' else file_size - 1
    except (ValueError, AttributeError):
        return None
    until = min(until, file_size - 1)
    if start < 0 or start >= file_size or until < start:
        return None
    return start, until
