"""Production-safe, single-flight, datasource-isolated schema metadata cache.

Eliminates redundant full SQLAlchemy reflection during SQL execution while
preserving live schema-change detection (SchemaChangedError) and strict
user/datasource isolation.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import logging
import os
import threading
import time
from typing import Any, Callable

LOG = logging.getLogger("atlas.schema_cache")

DEFAULT_TTL_SECONDS = float(os.getenv("ATLAS_SCHEMA_METADATA_CACHE_TTL_SECONDS", "300"))
DEFAULT_MAX_ENTRIES = int(os.getenv("ATLAS_SCHEMA_METADATA_CACHE_MAX_ENTRIES", "256"))


@dataclass
class _CacheEntry:
    fingerprint: str
    metadata: dict[str, Any]
    stored_at: float


class _InFlight:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: dict[str, Any] | None = None
        self.error: BaseException | None = None


def _is_valid_metadata(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("tables"), dict)


def datasource_cache_key(connector: Any, *, authorization_context: str | None = None) -> tuple:
    """Build a strict isolation key scoped to user/auth context + connector instance + connection identity."""
    auth = authorization_context
    if auth is None:
        auth = getattr(connector, "authorization_context", "local")
    return (
        str(auth or "local"),
        id(connector),
        str(getattr(connector, "connection_id", "")),
        str(getattr(connector, "dialect", "")),
        str(getattr(connector, "host", "")),
        int(getattr(connector, "port", 0) or 0),
        str(getattr(connector, "database_name", "")),
        str(getattr(connector, "username", "")),
    )


class SchemaMetadataCache:
    """Thread-safe schema metadata cache with per-datasource single-flight deduplication."""

    def __init__(self, *, ttl_seconds: float = DEFAULT_TTL_SECONDS, max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self.max_entries = max(16, int(max_entries))
        self._lock = threading.Lock()
        self._entries: dict[tuple, _CacheEntry] = {}
        self._inflight: dict[tuple, _InFlight] = {}
        self._stats: dict[str, int] = {
            "hits": 0,
            "misses": 0,
            "singleflight_waits": 0,
            "reflections": 0,
            "invalidations": 0,
            "fingerprint_changes": 0,
            "fallbacks": 0,
        }

    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stats)

    def reset_stats(self) -> None:
        with self._lock:
            for k in self._stats:
                self._stats[k] = 0

    def _probe_fingerprint(self, connector: Any) -> str | None:
        probe = getattr(connector, "get_schema_fingerprint", None)
        if not callable(probe):
            return None
        try:
            fp = probe()
            if isinstance(fp, str) and fp.strip():
                return fp.strip()
            return None
        except Exception as exc:
            LOG.warning("schema_fingerprint_probe_failed error_type=%s", type(exc).__name__)
            return None

    def get_or_reflect(
        self,
        connector: Any,
        *,
        authorization_context: str | None = None,
        force_refresh: bool = False,
        reflect_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Return validated schema metadata, using cache only when live fingerprint matches.

        Falls back safely to fresh reflection if fingerprint probing is unavailable or fails.
        """
        reader = reflect_fn or getattr(connector, "get_schema_metadata", None)
        if not callable(reader):
            raise AttributeError("Connector does not provide get_schema_metadata()")

        fingerprint = None if force_refresh else self._probe_fingerprint(connector)
        if fingerprint is None and not force_refresh:
            # No reliable live schema version available (e.g. mock/custom connector or probe failure):
            # never risk serving stale metadata; perform fresh reflection safely.
            with self._lock:
                self._stats["fallbacks"] += 1
                self._stats["reflections"] += 1
            return reader()

        key = datasource_cache_key(connector, authorization_context=authorization_context)
        now = time.monotonic()

        # Fast path + single-flight coordination under short-lived lock
        flight: _InFlight | None = None
        is_leader = False
        with self._lock:
            if not force_refresh:
                entry = self._entries.get(key)
                if entry is not None:
                    if entry.fingerprint == fingerprint and (now - entry.stored_at) < self.ttl_seconds:
                        if _is_valid_metadata(entry.metadata):
                            self._stats["hits"] += 1
                            return copy.deepcopy(entry.metadata)
                        self._entries.pop(key, None)
                    elif entry.fingerprint != fingerprint:
                        self._stats["fingerprint_changes"] += 1
                        self._entries.pop(key, None)

            existing_flight = self._inflight.get(key)
            if existing_flight is not None:
                flight = existing_flight
                self._stats["singleflight_waits"] += 1
            else:
                flight = _InFlight()
                self._inflight[key] = flight
                self._stats["misses"] += 1
                is_leader = True

        if not is_leader:
            from agent.cancellation import check_cancelled
            while not flight.event.wait(timeout=0.05):
                check_cancelled()
            if flight.error is not None:
                raise flight.error
            if _is_valid_metadata(flight.result):
                return copy.deepcopy(flight.result)
            # Defensive fallback if leader returned unexpected payload
            with self._lock:
                self._stats["fallbacks"] += 1
                self._stats["reflections"] += 1
            return reader()

        # Leader performs the single reflection outside self._lock
        try:
            with self._lock:
                self._stats["reflections"] += 1
            fresh = reader()
            if not _is_valid_metadata(fresh):
                raise ValueError("Schema reflection returned invalid metadata structure")
            fresh_fp = fingerprint or self._probe_fingerprint(connector)
            flight.result = fresh
            if fresh_fp is not None:
                with self._lock:
                    if len(self._entries) >= self.max_entries:
                        oldest_key = min(self._entries.items(), key=lambda kv: kv[1].stored_at)[0]
                        self._entries.pop(oldest_key, None)
                    self._entries[key] = _CacheEntry(
                        fingerprint=fresh_fp,
                        metadata=copy.deepcopy(fresh),
                        stored_at=time.monotonic(),
                    )
            return copy.deepcopy(fresh)
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            flight.event.set()
            with self._lock:
                if self._inflight.get(key) is flight:
                    self._inflight.pop(key, None)

    def invalidate(self, connector: Any = None, *, authorization_context: str | None = None) -> int:
        """Invalidate cached entries for a specific connector or all connectors."""
        removed = 0
        with self._lock:
            if connector is None:
                removed = len(self._entries)
                self._entries.clear()
            else:
                conn_id = id(connector)
                target_auth = str(authorization_context) if authorization_context is not None else None
                to_remove = [
                    k for k in self._entries
                    if k[1] == conn_id and (target_auth is None or k[0] == target_auth)
                ]
                for k in to_remove:
                    self._entries.pop(k, None)
                removed = len(to_remove)
            self._stats["invalidations"] += max(1, removed) if connector is not None or removed else 0
        return removed


_GLOBAL_CACHE = SchemaMetadataCache()


def get_schema_metadata_cache() -> SchemaMetadataCache:
    return _GLOBAL_CACHE


def get_cached_schema_metadata(
    connector: Any,
    *,
    authorization_context: str | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    return _GLOBAL_CACHE.get_or_reflect(
        connector,
        authorization_context=authorization_context,
        force_refresh=force_refresh,
    )


def invalidate_schema_metadata(connector: Any = None, *, authorization_context: str | None = None) -> int:
    return _GLOBAL_CACHE.invalidate(connector, authorization_context=authorization_context)


def hash_fingerprint_parts(*parts: Any) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
