"""Memory guard for the 512 MB free instance.

Render stops the whole instance when it goes over 512 MB, which drops every
request in flight and the running analysis. Heavy requests check the current
memory first and are turned away with a 503 ("try again shortly") instead, and
every request that ends with high memory is logged so the cause can be found.
"""

import ctypes
import gc
import logging
import os
import re

logger = logging.getLogger(__name__)
LIMIT_MB = int(os.getenv("MEMORY_GUARD_MB", "400"))
WARN_MB = int(os.getenv("MEMORY_WARN_MB", "320"))
HEAVY = re.compile(r"^/api/(roofprints|map-features|water-bodies|siting/review|solar-potential|solar-estimate"
                   r"|regulations/check|capacity-preview|designs/[^/]+/runs|candidates/[^/]+/weather)(/|$)")
BUSY_MESSAGE = "서버 메모리가 부족해 이 요청을 잠시 멈췄습니다. 10초쯤 뒤에 다시 시도하세요."


def rss_mb():
    """Resident memory of this process in MB (Linux); None elsewhere."""
    try:
        with open("/proc/self/statm") as handle:
            pages = int(handle.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") / 2**20
    except (OSError, ValueError, IndexError):
        return None


def release():
    """Hand freed buffers back to the OS (glibc keeps them per thread otherwise)."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):  # not glibc (macOS, Windows, musl)
        pass


def has_headroom(limit_mb=None):
    limit = LIMIT_MB if limit_mb is None else limit_mb
    current = rss_mb()
    if current is None or current < limit:
        return True
    release()
    current = rss_mb()
    return current is None or current < limit


def is_heavy(path):
    return bool(HEAVY.match(path))


def report(method, path, before, after):
    if before is None or after is None:
        return
    if after >= WARN_MB or after - before >= 40:
        logger.warning("memory %s %s: %.0f → %.0f MB", method, path, before, after)
