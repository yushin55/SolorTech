"""Reuse of the weather-driven part of an analysis (step ③ 발전량).

Steps ④~⑥ (공사비·수익·재무) are arithmetic and take milliseconds, but every
run used to recompute 30 years of hourly pvlib physics even when only a cost
or a price changed. The physics depends only on the site, the energy-relevant
equipment inputs, the weather years and the engine version, so its outputs are
stored under a hash of exactly those inputs and reused.

Two tiers: a small in-process LRU, and the app's repository (Firestore on
Cloud Run, SQLite locally) so a hit survives restarts and is shared between
instances. Both a hit and a miss return the same JSON-normalised value, so a
result never depends on whether the cache was used. Cache trouble is logged and
treated as a miss; it never fails an analysis.
"""

import copy
import hashlib
import json
import logging
import threading
from collections import OrderedDict
from datetime import datetime, timezone

import numpy as np

logger = logging.getLogger(__name__)

KIND = "energy_cache"
SCHEMA = 1
MEMORY_SIZE = 16

_memory = OrderedDict()
_lock = threading.Lock()
_repository = None


def configure(repository):
    """Use ``repository`` (get/put of JSON documents) as the persistent tier."""
    global _repository
    _repository = repository


def _plain(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def _key_default(value):
    try:
        return _plain(value)
    except TypeError:
        return repr(value)


def make_key(**parts):
    payload = json.dumps({"schema": SCHEMA, **parts}, sort_keys=True, default=_key_default,
                         separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:40]


def _remember(key, value):
    with _lock:
        _memory[key] = value
        _memory.move_to_end(key)
        while len(_memory) > MEMORY_SIZE:
            _memory.popitem(last=False)


def get_or_compute(key, compute):
    """Cached value for ``key``, else ``compute()`` stored under it. Always a fresh copy."""
    with _lock:
        value = _memory.get(key)
        if value is not None:
            _memory.move_to_end(key)
    if value is not None:
        return copy.deepcopy(value)
    repository = _repository
    if repository is not None:
        try:
            stored = repository.get(KIND, key)
        except Exception as error:
            logger.warning("energy cache read failed: %s", error)
            stored = None
        if stored and stored.get("schema") == SCHEMA:
            _remember(key, stored["value"])
            return copy.deepcopy(stored["value"])
    value = compute()
    try:
        value = json.loads(json.dumps(value, default=_plain, allow_nan=False))
    except (TypeError, ValueError) as error:
        logger.warning("energy result not cacheable: %s", error)
        return value
    _remember(key, value)
    if repository is not None:
        try:
            repository.put(KIND, {"id": key, "schema": SCHEMA, "value": value,
                                  "created_at": datetime.now(timezone.utc).isoformat()})
        except Exception as error:
            logger.warning("energy cache write failed: %s", error)
    return copy.deepcopy(value)


def clear_memory():
    with _lock:
        _memory.clear()


def _register():
    from . import memory

    memory.on_pressure(clear_memory)


_register()
