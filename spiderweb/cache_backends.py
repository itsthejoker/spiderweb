from __future__ import annotations

import base64
import hashlib
import importlib
import json
import math
import numbers
import os
import re
import tempfile
import threading
import time
import uuid
import weakref
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import delete, func, select

from spiderweb.exceptions import ConfigError
from spiderweb.models.cache import CacheEntry

__all__ = [
    "BaseCache",
    "DatabaseCache",
    "FileCache",
    "InMemoryCache",
    "MemcachedCache",
    "RedisCache",
]


def _validate_ttl(value):
    if isinstance(value, bool) or not isinstance(value, numbers.Number):
        raise ConfigError("Cache ttl must be a finite, nonnegative number of seconds.")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(
            "Cache ttl must be a finite, nonnegative number of seconds."
        ) from exc
    if not math.isfinite(result) or result < 0:
        raise ConfigError("Cache ttl must be a finite, nonnegative number of seconds.")
    return result


def _validate_max_size(value):
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
    ):
        raise ConfigError("Cache max_size must be a positive integer or None.")
    return value


def _hash_key(key):
    if isinstance(key, str):
        key = key.encode("utf-8", errors="surrogatepass")
    if not isinstance(key, bytes):
        raise TypeError("Cache keys must be strings or bytes.")
    return hashlib.sha256(key).hexdigest()


def _copy_bytes(value):
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise TypeError("Cache values must be bytes.")
    return bytes(value)


def _pack(value, expires_at):
    return json.dumps(
        {
            "value": base64.b64encode(value).decode("ascii"),
            "expires_at": expires_at,
        },
        allow_nan=False,
        separators=(",", ":"),
    ).encode("ascii")


def _unpack(value, now):
    payload = json.loads(value)
    if not isinstance(payload, dict):
        return None
    expires_at = payload["expires_at"]
    if (
        isinstance(expires_at, bool)
        or not isinstance(expires_at, (int, float))
        or not math.isfinite(expires_at)
        or expires_at <= now
    ):
        return None
    return base64.b64decode(payload["value"], validate=True)


class BaseCache:
    def __init__(self, ttl=60, max_size=None):
        self.ttl = _validate_ttl(ttl)
        self.max_size = self.validate_max_size(max_size)

    def init_app(self, router):
        pass

    def resolve_ttl(self, ttl=None):
        return self.ttl if ttl is None else _validate_ttl(ttl)

    def validate_max_size(self, value):
        return _validate_max_size(value)

    def get(self, key) -> bytes | None:
        raise NotImplementedError

    def set(self, key, value: bytes, ttl=None, max_size=None) -> None:
        raise NotImplementedError

    def delete(self, key) -> None:
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError


class InMemoryCache(BaseCache):
    _expiry_batch_size = 16

    def __init__(self, ttl=60, max_size=1024, *, max_bytes=16 * 1024 * 1024):
        super().__init__(ttl=ttl, max_size=max_size)
        if max_bytes is not None and (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or max_bytes <= 0
        ):
            raise ConfigError("Cache max_bytes must be a positive integer or None.")
        self.max_bytes = max_bytes
        self._entries = OrderedDict()
        self._expiry_queue = OrderedDict()
        self._stored_bytes = 0
        self._lock = threading.RLock()

    def _remove(self, key):
        entry = self._entries.pop(key, None)
        if entry is not None:
            del self._expiry_queue[key]
            self._stored_bytes -= len(entry[1])

    def _prune_expired(self, now):
        for _ in range(min(self._expiry_batch_size, len(self._expiry_queue))):
            key = next(iter(self._expiry_queue))
            if self._entries[key][0] <= now:
                self._remove(key)
            else:
                self._expiry_queue.move_to_end(key)

    def get(self, key) -> bytes | None:
        key = _hash_key(key)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= time.time():
                self._remove(key)
                return None
            self._entries.move_to_end(key)
            return value

    def set(self, key, value: bytes, ttl=None, max_size=None) -> None:
        key = _hash_key(key)
        value = _copy_bytes(value)
        ttl = self.resolve_ttl(ttl)
        limit = self.max_size if max_size is None else self.validate_max_size(max_size)
        value_size = len(value)
        with self._lock:
            now = time.time()
            self._remove(key)
            self._prune_expired(now)
            if ttl == 0 or (self.max_bytes is not None and value_size > self.max_bytes):
                return
            self._entries[key] = (now + ttl, value)
            self._expiry_queue[key] = None
            self._stored_bytes += value_size
            while (limit is not None and len(self._entries) > limit) or (
                self.max_bytes is not None and self._stored_bytes > self.max_bytes
            ):
                self._remove(next(iter(self._entries)))

    def delete(self, key) -> None:
        key = _hash_key(key)
        with self._lock:
            self._remove(key)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._expiry_queue.clear()
            self._stored_bytes = 0


_file_locks = weakref.WeakValueDictionary()
_file_locks_guard = threading.RLock()
_file_name = re.compile(r"spiderweb-cache-[0-9a-f]{64}\.json\Z")


class FileCache(BaseCache):
    def __init__(self, ttl=60, max_size=None, path=None):
        super().__init__(ttl=ttl, max_size=max_size)
        self.path = Path(path) if path is not None else Path.cwd() / ".spidercache"
        self.path = self.path.resolve()
        self.path.mkdir(parents=True, exist_ok=True)
        with _file_locks_guard:
            self._lock = _file_locks.setdefault(str(self.path), threading.RLock())

    @contextmanager
    def _directory_lock(self):
        with self._lock:
            descriptor = os.open(
                self.path / ".spiderweb-cache.lock",
                os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with os.fdopen(descriptor, "r+b") as lock_file, self._lock_file(lock_file):
                yield

    @contextmanager
    def _lock_file(self, lock_file):
        if os.name == "nt":
            locking = importlib.import_module("msvcrt")
            if lock_file.seek(0, os.SEEK_END) == 0:
                lock_file.write(b"\x00")
                lock_file.flush()
            lock_file.seek(0)
            locking.locking(lock_file.fileno(), locking.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                locking.locking(lock_file.fileno(), locking.LK_UNLCK, 1)
        else:
            locking = importlib.import_module("fcntl")
            locking.flock(lock_file.fileno(), locking.LOCK_EX)
            try:
                yield
            finally:
                locking.flock(lock_file.fileno(), locking.LOCK_UN)

    def _path(self, key):
        return self.path / f"spiderweb-cache-{_hash_key(key)}.json"

    def _paths(self):
        return [
            path
            for path in self.path.glob("spiderweb-cache-*.json")
            if _file_name.fullmatch(path.name)
            and not path.is_symlink()
            and path.is_file()
        ]

    def _read(self, path, now):
        try:
            if path.is_symlink():
                return None
            return _unpack(path.read_bytes(), now)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return None

    def _prune(self, now, limit, newest=None):
        entries = []
        for path in self._paths():
            if self._read(path, now) is None:
                path.unlink(missing_ok=True)
            else:
                try:
                    entries.append(
                        (path == newest, path.stat().st_mtime_ns, path.name, path)
                    )
                except FileNotFoundError:
                    pass
        if limit is not None:
            entries.sort()
            for _, _, _, path in entries[: max(0, len(entries) - limit)]:
                path.unlink(missing_ok=True)

    def get(self, key) -> bytes | None:
        with self._directory_lock():
            return self._read(self._path(key), time.time())

    def set(self, key, value: bytes, ttl=None, max_size=None) -> None:
        path = self._path(key)
        value = _copy_bytes(value)
        ttl = self.resolve_ttl(ttl)
        limit = self.max_size if max_size is None else self.validate_max_size(max_size)
        with self._directory_lock():
            now = time.time()
            self._prune(now, None)
            if ttl == 0:
                path.unlink(missing_ok=True)
                return
            payload = _pack(value, now + ttl)
            descriptor, temporary = tempfile.mkstemp(
                dir=self.path, prefix=".spiderweb-cache-", suffix=".tmp"
            )
            temporary = Path(temporary)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(payload)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
            self._prune(now, limit, newest=path)

    def delete(self, key) -> None:
        with self._directory_lock():
            self._path(key).unlink(missing_ok=True)

    def clear(self) -> None:
        with self._directory_lock():
            for path in self._paths():
                path.unlink(missing_ok=True)


class DatabaseCache(BaseCache):
    def __init__(self, ttl=60, max_size=None):
        super().__init__(ttl=ttl, max_size=max_size)
        self._session_factory = None
        self._lock = threading.RLock()

    def init_app(self, router):
        factory = getattr(router, "db_session_factory", None)
        if not callable(factory):
            raise ConfigError(
                "DatabaseCache requires a router with an initialized db_session_factory."
            )
        with self._lock:
            self._session_factory = factory

    @contextmanager
    def _session(self):
        if self._session_factory is None:
            raise ConfigError(
                "DatabaseCache is not bound to an app. Call init_app(router) after "
                "initializing the router database."
            )
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def get(self, key) -> bytes | None:
        key = _hash_key(key)
        with self._lock, self._session() as session:
            entry = session.get(CacheEntry, key)
            if entry is None:
                return None
            cutoff = time.time()
            if entry.expires_at <= cutoff:
                session.execute(
                    delete(CacheEntry)
                    .where(CacheEntry.key == key, CacheEntry.expires_at <= cutoff)
                    .execution_options(synchronize_session=False)
                )
                return None
            return bytes(entry.value)

    def set(self, key, value: bytes, ttl=None, max_size=None) -> None:
        key = _hash_key(key)
        value = _copy_bytes(value)
        ttl = self.resolve_ttl(ttl)
        limit = self.max_size if max_size is None else self.validate_max_size(max_size)
        with self._lock, self._session() as session:
            now = time.time()
            session.execute(delete(CacheEntry).where(CacheEntry.expires_at <= now))
            if ttl == 0:
                session.execute(delete(CacheEntry).where(CacheEntry.key == key))
                return
            entry = session.get(CacheEntry, key)
            if entry is None:
                entry = CacheEntry(key=key, created_at=now)
                session.add(entry)
            entry.value = value
            entry.expires_at = now + ttl
            entry.updated_at = now
            session.flush()
            if limit is not None:
                count = session.scalar(select(func.count()).select_from(CacheEntry))
                if count > limit:
                    oldest = list(
                        session.scalars(
                            select(CacheEntry.key)
                            .where(CacheEntry.key != key)
                            .order_by(
                                CacheEntry.updated_at,
                                CacheEntry.created_at,
                                CacheEntry.key,
                            )
                            .limit(count - limit)
                        )
                    )
                    session.execute(
                        delete(CacheEntry).where(CacheEntry.key.in_(oldest))
                    )

    def delete(self, key) -> None:
        with self._lock, self._session() as session:
            session.execute(delete(CacheEntry).where(CacheEntry.key == _hash_key(key)))

    def clear(self) -> None:
        with self._lock, self._session() as session:
            session.execute(delete(CacheEntry))


class _ServerCache(BaseCache):
    def validate_max_size(self, value):
        value = _validate_max_size(value)
        if value is not None:
            raise ConfigError(
                f"{type(self).__name__} does not support max_size. "
                "Configure capacity on the cache server instead."
            )


class RedisCache(_ServerCache):
    _prefix = "spiderweb:cache:"

    def __init__(self, ttl=60, host="localhost", port=6379, db=0, **kwargs):
        super().__init__(ttl=ttl, max_size=kwargs.pop("max_size", None))
        try:
            redis = importlib.import_module("redis")
        except ImportError as exc:
            raise ConfigError(
                "RedisCache requires redis. Install it with "
                "pip install 'spiderweb-framework[redis]'."
            ) from exc
        kwargs["decode_responses"] = False
        self.client = redis.Redis(host=host, port=port, db=db, **kwargs)

    def _key(self, key):
        return self._prefix + _hash_key(key)

    def get(self, key) -> bytes | None:
        value = self.client.get(self._key(key))
        return None if value is None else _copy_bytes(value)

    def set(self, key, value: bytes, ttl=None, max_size=None) -> None:
        self.validate_max_size(max_size)
        value = _copy_bytes(value)
        ttl = self.resolve_ttl(ttl)
        key = self._key(key)
        if ttl == 0:
            self.client.delete(key)
            return
        maximum = (2**63 - 1) - math.ceil(time.time() * 1000) - 1
        milliseconds = math.ceil(ttl * 1000) if ttl < maximum / 1000 else maximum
        if not self.client.set(key, value, px=max(1, milliseconds)):
            raise RuntimeError("RedisCache could not store the cache entry.")

    def delete(self, key) -> None:
        self.client.delete(self._key(key))

    def clear(self) -> None:
        pattern = re.compile(re.escape(self._prefix) + r"[0-9a-f]{64}\Z")
        for key in self.client.scan_iter(match=self._prefix + "*"):
            name = (
                key.decode("ascii", errors="replace") if isinstance(key, bytes) else key
            )
            if isinstance(name, str) and pattern.fullmatch(name):
                self.client.delete(key)


class MemcachedCache(_ServerCache):
    """Clear rotates a shared namespace; old values expire or are server-evicted."""

    _prefix = "spiderweb:cache:"
    _generation_key = _prefix + "generation"
    _relative_limit = 60 * 60 * 24 * 30

    def __init__(self, ttl=60, servers=None, **kwargs):
        super().__init__(ttl=ttl, max_size=kwargs.pop("max_size", None))
        try:
            pylibmc = importlib.import_module("pylibmc")
        except ImportError as exc:
            raise ConfigError(
                "MemcachedCache requires pylibmc. Install it with "
                "pip install 'spiderweb-framework[memcached]'."
            ) from exc

        class BytesClient(pylibmc.Client):
            def serialize(self, value):
                return _copy_bytes(value), 0

            def deserialize(self, value, flags):
                if flags != 0 or not isinstance(value, bytes):
                    raise pylibmc.CacheMiss
                return value

        self.client = BytesClient(servers or ["127.0.0.1"], binary=True, **kwargs)
        self._lock = threading.RLock()

    def _generation(self):
        current = self.client.get(self._generation_key)
        if isinstance(current, bytes):
            current = current.decode("ascii", errors="replace")
        if isinstance(current, str) and re.fullmatch(r"[0-9a-f]{32}", current):
            return current
        token = uuid.uuid4().hex
        if current is None:
            if self.client.add(self._generation_key, token.encode("ascii"), time=0):
                return token
            current = self.client.get(self._generation_key)
            if isinstance(current, bytes):
                current = current.decode("ascii", errors="replace")
            if isinstance(current, str) and re.fullmatch(r"[0-9a-f]{32}", current):
                return current
            raise RuntimeError("MemcachedCache could not initialize its namespace.")
        if not self.client.set(self._generation_key, token.encode("ascii"), time=0):
            raise RuntimeError("MemcachedCache could not repair its namespace.")
        return token

    def _key(self, key):
        return f"{self._prefix}{self._generation()}:{_hash_key(key)}"

    def get(self, key) -> bytes | None:
        with self._lock:
            value = self.client.get(self._key(key))
            if value is None:
                return None
            try:
                return _unpack(value, time.time())
            except (ValueError, TypeError, KeyError, OverflowError):
                return None

    def set(self, key, value: bytes, ttl=None, max_size=None) -> None:
        self.validate_max_size(max_size)
        value = _copy_bytes(value)
        ttl = self.resolve_ttl(ttl)
        with self._lock:
            key = self._key(key)
            if ttl == 0:
                self.client.delete(key)
                return
            expires_at = time.time() + ttl
            if ttl <= self._relative_limit:
                native_ttl = max(1, math.ceil(ttl))
            elif expires_at <= 2**32 - 1:
                native_ttl = math.ceil(expires_at)
            else:
                native_ttl = 0
            if not self.client.set(key, _pack(value, expires_at), time=native_ttl):
                raise RuntimeError("MemcachedCache could not store the cache entry.")

    def delete(self, key) -> None:
        with self._lock:
            self.client.delete(self._key(key))

    def clear(self) -> None:
        with self._lock:
            if not self.client.set(
                self._generation_key, uuid.uuid4().hex.encode("ascii"), time=0
            ):
                raise RuntimeError("MemcachedCache could not clear its namespace.")
