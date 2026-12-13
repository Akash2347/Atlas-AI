"""Per-workspace bounded caches; values are copied and never contain result rows."""
from collections import OrderedDict
import copy
import hashlib
import json
from threading import RLock
import time


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


class ReasoningCache:
    def __init__(self, capacity=128, ttl=600):
        self.capacity, self.ttl = capacity, ttl
        self._items = OrderedDict()
        self._lock = RLock()

    def get(self, key):
        with self._lock:
            entry = self._items.get(key)
            if not entry:
                return None
            timestamp, value = entry
            if time.monotonic() - timestamp >= self.ttl:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return copy.deepcopy(value)

    def put(self, key, value):
        with self._lock:
            self._items[key] = (time.monotonic(), copy.deepcopy(value))
            self._items.move_to_end(key)
            while len(self._items) > self.capacity:
                self._items.popitem(last=False)

    def clear(self):
        with self._lock:
            self._items.clear()
