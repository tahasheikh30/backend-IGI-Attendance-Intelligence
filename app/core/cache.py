"""
A small in-memory cache for expensive, read-only answers.

The dashboards recompute the same numbers for every user who opens the same page, and an upload is the
only thing that changes them. So answers are cached against a *data version* (see
``app.services.data_version``): a new upload or a deletion changes the version, which makes every older
entry unreachable at once, with no invalidation list to keep correct.

Behaviour worth knowing:

* Single flight: when several requests ask for the same missing answer at the same moment, one computes
  it and the rest wait for that result, instead of all hitting the database together.
* Bounded: least recently used entries are dropped past ``max_entries``, and nothing lives longer than
  ``ttl_seconds``, as a backstop if the data is ever changed behind the application's back.
* Cached values are shared between requests, so callers must treat them as read-only.
* Per process: with several worker processes each keeps its own copy (still correct, as the version is
  read from the database).
"""

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import TypeVar

T = TypeVar("T")


class ResultCache:
    def __init__(self, max_entries: int = 512, ttl_seconds: float = 600.0, now: Callable[[], float] = time.monotonic) -> None:
        self._max_entries = max_entries
        self._ttl = ttl_seconds
        self._now = now
        self._entries: OrderedDict[Hashable, tuple[float, object]] = OrderedDict()
        self._lock = threading.Lock()
        self._in_flight: dict[Hashable, threading.Lock] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def _lookup(self, key: Hashable) -> tuple[bool, object]:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return False, None
            stored_at, value = entry
            if self._now() - stored_at >= self._ttl:
                del self._entries[key]
                return False, None
            self._entries.move_to_end(key)
            return True, value

    def get_or_compute(self, key: Hashable, compute: Callable[[], T]) -> T:
        hit, value = self._lookup(key)
        if hit:
            return value  # type: ignore[return-value]

        with self._lock:
            gate = self._in_flight.setdefault(key, threading.Lock())
        with gate:
            # Someone may have filled it while this request waited for the gate.
            hit, value = self._lookup(key)
            if hit:
                return value  # type: ignore[return-value]
            try:
                value = compute()
            finally:
                with self._lock:
                    self._in_flight.pop(key, None)
            with self._lock:
                self._entries[key] = (self._now(), value)
                self._entries.move_to_end(key)
                while len(self._entries) > self._max_entries:
                    self._entries.popitem(last=False)
            return value
