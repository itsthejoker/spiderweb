import builtins
import importlib
import json
import math
import multiprocessing
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from spiderweb.cache_backends import (
    BaseCache,
    DatabaseCache,
    FileCache,
    InMemoryCache,
    MemcachedCache,
    RedisCache,
)
from spiderweb.db import Base, create_session_factory, create_sqlite_engine
from spiderweb.exceptions import ConfigError
from spiderweb.models.cache import CacheEntry


@pytest.fixture
def clock(monkeypatch):
    current = [1_800_000_000.0]
    monkeypatch.setattr(time, "time", lambda: current[0])
    return current


@pytest.fixture
def database(tmp_path):
    engine = create_sqlite_engine(tmp_path / "cache.sqlite")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    yield SimpleNamespace(db_session_factory=factory)
    engine.dispose()


@pytest.fixture
def remote_modules(monkeypatch):
    redis_data = {}
    memcached_data = {}

    class FakeRedis:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.data = redis_data
            self.calls = []

        def get(self, key):
            if isinstance(key, bytes):
                key = key.decode("ascii")
            entry = self.data.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if expires_at is not None and expires_at <= time.time():
                self.data.pop(key, None)
                return None
            return value

        def set(self, key, value, px=None):
            self.calls.append((key, value, px))
            expiry = None if px is None else time.time() + px / 1000
            self.data[key] = (value, expiry)
            return True

        def delete(self, key):
            if isinstance(key, bytes):
                key = key.decode("ascii")
            self.data.pop(key, None)

        def scan_iter(self, match):
            self.scan_match = match
            return iter([key.encode("ascii") for key in list(self.data)])

    class FakeMemcached:
        def __init__(self, servers, **kwargs):
            self.servers = servers
            self.kwargs = kwargs
            self.data = memcached_data
            self.calls = []

        def get(self, key):
            entry = self.data.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if expires_at is not None and expires_at <= time.time():
                self.data.pop(key, None)
                return None
            return value

        def set(self, key, value, time=0):
            now = sys.modules["time"].time()
            expiry = None if time == 0 else (now + time if time <= 2592000 else time)
            self.data[key] = (value, expiry)
            self.calls.append((key, value, time))
            return True

        def add(self, key, value, time=0):
            if self.get(key) is not None:
                return False
            return self.set(key, value, time=time)

        def delete(self, key):
            self.data.pop(key, None)

    monkeypatch.setitem(sys.modules, "redis", SimpleNamespace(Redis=FakeRedis))
    monkeypatch.setitem(sys.modules, "pylibmc", SimpleNamespace(Client=FakeMemcached))
    return SimpleNamespace(redis=redis_data, memcached=memcached_data)


@pytest.fixture(params=["memory", "file", "database", "redis", "memcached"])
def backend(request, tmp_path, database, remote_modules):
    if request.param == "memory":
        return InMemoryCache()
    if request.param == "file":
        return FileCache(path=tmp_path / "files")
    if request.param == "database":
        result = DatabaseCache()
        result.init_app(database)
        return result
    if request.param == "redis":
        return RedisCache()
    return MemcachedCache()


def test_backend_crud_and_expiry(backend, clock):
    assert backend.get("missing") is None
    key = "../unbounded/" + "\u2603" * 1000
    backend.set(key, b"\x00\xffopaque", ttl=0.5)
    assert backend.get(key) == b"\x00\xffopaque"
    clock[0] += 0.499
    assert backend.get(key) == b"\x00\xffopaque"
    clock[0] += 0.0011
    assert backend.get(key) is None
    backend.delete(key)
    backend.delete("missing")
    backend.set(key, b"", ttl=5)
    assert backend.get(key) == b""
    backend.delete(key)
    assert backend.get(key) is None
    backend.set("one", b"1")
    backend.set("two", b"2")
    backend.clear()
    assert backend.get("one") is None
    assert backend.get("two") is None


def test_zero_ttl_removes_existing_value(backend):
    backend.set("key", b"before")
    backend.set("key", b"after", ttl=0)
    assert backend.get("key") is None
    backend.ttl = 0
    backend.set("key", b"not stored")
    assert backend.get("key") is None


def test_backend_copies_mutable_bytes(backend):
    original = bytearray(b"opaque")
    backend.set("key", original)
    original[:] = b"edited"
    assert backend.get("key") == b"opaque"
    assert isinstance(backend.get("key"), bytes)
    backend.set("view", memoryview(b"bytes"))
    assert backend.get("view") == b"bytes"
    with pytest.raises(TypeError, match="bytes"):
        backend.set("bad", {"unsafe": "object"})


@pytest.mark.parametrize(
    "value", [None, True, False, -1, "60", math.inf, -math.inf, math.nan, 1j]
)
def test_invalid_ttl_constructor(value, tmp_path, remote_modules):
    for kind in (BaseCache, InMemoryCache, DatabaseCache, RedisCache, MemcachedCache):
        with pytest.raises(ConfigError, match="ttl"):
            kind(ttl=value)
    with pytest.raises(ConfigError, match="ttl"):
        FileCache(ttl=value, path=tmp_path)


@pytest.mark.parametrize("value", [True, -0.1, "1", math.inf, math.nan, 1j])
def test_invalid_per_entry_ttl(backend, value):
    with pytest.raises(ConfigError, match="ttl"):
        backend.set("key", b"value", ttl=value)
    assert backend.get("key") is None


@pytest.mark.parametrize("value", [0, 0.1, 1, Decimal("0.5")])
def test_valid_ttl_resolution(value):
    backend = BaseCache(ttl=value)
    assert backend.resolve_ttl(None) == float(value)
    assert backend.resolve_ttl(4.5) == 4.5
    assert backend.validate_max_size(None) is None
    assert backend.validate_max_size(3) == 3
    assert backend.init_app(None) is None


@pytest.mark.parametrize("value", [True, False, 0, -1, 0.5, "1"])
def test_invalid_max_size(value, tmp_path):
    for kind in (BaseCache, InMemoryCache, DatabaseCache):
        with pytest.raises(ConfigError, match="max_size"):
            kind(max_size=value)
    with pytest.raises(ConfigError, match="max_size"):
        FileCache(path=tmp_path, max_size=value)


@pytest.mark.parametrize("method", ["get", "set", "delete", "clear"])
def test_base_operations_are_abstract(method):
    arguments = {"get": ("key",), "set": ("key", b"value"), "delete": ("key",)}
    with pytest.raises(NotImplementedError):
        getattr(BaseCache(), method)(*arguments.get(method, ()))


def test_memory_lru_bound_and_expired_cleanup(clock):
    cache = InMemoryCache(max_size=2)
    cache.set("one", b"1")
    cache.set("two", b"2")
    assert cache.get("one") == b"1"
    cache.set("three", b"3")
    assert cache.get("two") is None
    cache.set("one", b"updated")
    cache.set("four", b"4")
    assert cache.get("three") is None
    cache.set("short", b"short", ttl=0.1)
    clock[0] += 1
    cache.set("new", b"new")
    assert cache.get("short") is None
    assert len(cache._entries) == 2
    cache.set("only", b"only", max_size=1)
    assert len(cache._entries) == 1
    assert cache.get("only") == b"only"


def test_memory_write_prunes_expired_entries_in_batches(clock):
    cache = InMemoryCache(max_size=None)
    cache.set("live", b"keep")
    for number in range(100):
        cache.set(f"expired-{number}", b"old", ttl=1)
    clock[0] += 1

    cache.set("fresh", b"new")
    assert 2 < len(cache._entries) < 101
    assert cache.get("expired-99") is None
    assert cache.get("live") == b"keep"
    for _ in range(100):
        cache.set("fresh", b"new")
    assert len(cache._entries) == 2


def test_memory_byte_budget_tracks_replacement_and_removal(clock):
    cache = InMemoryCache(max_size=None, max_bytes=5)
    cache.set("one", b"111")
    cache.set("two", b"22", ttl=1)
    cache.set("one", b"1")
    cache.set("three", b"33")
    assert cache.get("two") == b"22"
    clock[0] += 1
    assert cache.get("two") is None
    cache.set("four", b"44")
    cache.delete("three")
    cache.set("five", b"55")
    assert cache.get("one") == b"1"
    assert cache.get("four") == b"44"
    assert cache.get("five") == b"55"

    cache.set("five", b"oversized")
    assert cache.get("five") is None
    assert cache.get("one") == b"1"
    assert cache.get("four") == b"44"
    cache.set("six", b"666")
    assert cache.get("one") is None
    assert cache.get("four") == b"44"
    cache.set("six", b"", ttl=0)
    cache.set("seven", b"777")
    assert cache.get("four") == b"44"
    cache.clear()
    cache.set("full", b"12345")
    assert cache.get("full") == b"12345"


@pytest.mark.parametrize("value", [True, 0, -1, 1.5, "5"])
def test_invalid_memory_byte_budget(value):
    with pytest.raises(ConfigError, match="max_bytes"):
        InMemoryCache(max_bytes=value)


def test_memory_thread_safety():
    cache = InMemoryCache(max_size=20)

    def work(number):
        key = str(number % 30)
        cache.set(key, str(number).encode())
        value = cache.get(key)
        assert value is None or isinstance(value, bytes)
        if number % 3 == 0:
            cache.delete(key)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(work, range(500)))
    assert len(cache._entries) <= 20


def test_file_default_location(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cache = FileCache()
    assert cache.path == tmp_path / ".spidercache"
    cache.set("key", b"value")
    assert FileCache().get("key") == b"value"


def test_file_persistence_safe_names_and_isolated_clear(tmp_path):
    cache = FileCache(path=tmp_path)
    key = "../../outside/" + "x" * 1000
    cache.set(key, b"\xff\x00persistent")
    assert FileCache(path=tmp_path).get(key) == b"\xff\x00persistent"
    cache_files = list(tmp_path.glob("spiderweb-cache-*.json"))
    assert len(cache_files) == 1
    assert len(cache_files[0].name) < 100
    data = json.loads(cache_files[0].read_bytes())
    assert isinstance(data["value"], str)
    unrelated = tmp_path / "unrelated.json"
    unrelated.write_bytes(b"keep")
    misleading = tmp_path / "spiderweb-cache-not-a-digest.json"
    misleading.write_bytes(b"keep")
    directory = tmp_path / ("spiderweb-cache-" + "b" * 64 + ".json")
    directory.mkdir()
    cache.clear()
    assert unrelated.read_bytes() == b"keep"
    assert misleading.read_bytes() == b"keep"
    assert directory.is_dir()
    assert cache.get(key) is None


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[]",
        b"null",
        b"42",
        b"true",
        b'"scalar"',
        b"{}",
        b'{"value":"%%%","expires_at":1900000000}',
        b'{"value":"YQ==","expires_at":true}',
        b'{"value":"YQ==","expires_at":"1900000000"}',
        b'{"value":"YQ==","expires_at":NaN}',
        b'{"value":"YQ==","expires_at":Infinity}',
        b"\xff\x00",
    ],
)
def test_file_corruption_is_a_miss(tmp_path, clock, payload):
    cache = FileCache(path=tmp_path)
    cache.set("key", b"good")
    path = next(tmp_path.glob("*.json"))
    path.write_bytes(payload)
    assert cache.get("key") is None
    cache.set("other", b"valid")
    assert not path.exists()
    assert cache.get("other") == b"valid"


def test_file_expiry_cleanup_and_oldest_bound(tmp_path, clock):
    cache = FileCache(path=tmp_path, max_size=2)
    cache.set("one", b"1")
    first = next(tmp_path.glob("*.json"))
    first.touch()
    os.utime(first, ns=(1, 1))
    clock[0] += 1
    cache.set("two", b"2")
    clock[0] += 1
    cache.set("three", b"3")
    assert cache.get("one") is None
    assert cache.get("two") == b"2"
    assert cache.get("three") == b"3"
    cache.set("short", b"short", ttl=1, max_size=3)
    clock[0] += 1
    assert cache.get("short") is None
    cache.set("last", b"last", max_size=1)
    assert len(list(tmp_path.glob("*.json"))) == 1
    assert cache.get("last") == b"last"


def test_file_instances_share_lock_and_atomic_writes(tmp_path):
    caches = [FileCache(path=tmp_path) for _ in range(4)]
    assert all(cache._lock is caches[0]._lock for cache in caches)

    def work(number):
        cache = caches[number % len(caches)]
        cache.set("shared", b"x" * 10000)
        assert cache.get("shared") == b"x" * 10000

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(work, range(80)))
    assert len(list(tmp_path.glob("spiderweb-cache-*.json"))) == 1


def _file_operation_worker(path, operation, started, finished):
    cache = FileCache(path=path, max_size=1)
    started.set()
    if operation == "set":
        cache.set("second", b"second")
    elif operation == "refresh":
        cache.set("key", b"fresh")
    elif operation == "zero":
        cache.set("key", b"disabled", ttl=0)
    elif operation == "get":
        cache.get("key")
    elif operation == "delete":
        cache.delete("key")
    else:
        cache.clear()
    finished.set()


def _file_paused_prune_worker(path, scenario, paused, resume):
    class PausedCache(FileCache):
        def _read(self, entry_path, now):
            result = super()._read(entry_path, now)
            if (
                scenario == "expired"
                and entry_path == self._path("key")
                and result is None
                and not paused.is_set()
            ):
                paused.set()
                if not resume.wait(15):
                    raise RuntimeError("Timed out waiting to finish expired cleanup.")
            return result

        def _prune(self, now, limit, newest=None):
            if scenario == "capacity" and limit is not None and not paused.is_set():
                paused.set()
                if not resume.wait(15):
                    raise RuntimeError("Timed out waiting to finish capacity cleanup.")
            return super()._prune(now, limit, newest=newest)

    cache = PausedCache(path=path, max_size=1)
    if scenario == "expired":
        cache.set("maintenance", b"disabled", ttl=0)
    else:
        cache.set("first", b"first")


@pytest.mark.parametrize(
    "operation", ["set", "refresh", "zero", "get", "delete", "clear"]
)
def test_file_directory_lock_excludes_other_processes(tmp_path, operation):
    cache = FileCache(path=tmp_path)
    cache.set("key", b"value")
    lock_path = tmp_path / ".spiderweb-cache.lock"
    lock_identity = lock_path.stat().st_ino
    context = multiprocessing.get_context("spawn")
    started = context.Event()
    finished = context.Event()
    worker = context.Process(
        target=_file_operation_worker, args=(tmp_path, operation, started, finished)
    )
    try:
        with cache._directory_lock():
            worker.start()
            assert started.wait(15)
            assert not finished.wait(0.2)
        assert finished.wait(15)
        worker.join(15)
        assert worker.exitcode == 0
        cache.clear()
        cache.delete("key")
        assert lock_path.stat().st_ino == lock_identity
    finally:
        if worker.is_alive():
            worker.terminate()
            worker.join(15)


@pytest.mark.parametrize("scenario", ["expired", "capacity"])
def test_file_process_pruning_preserves_refresh_and_capacity(tmp_path, scenario):
    cache = FileCache(path=tmp_path, max_size=1)
    unrelated = tmp_path / "user.json"
    unrelated.write_bytes(b"keep")
    if scenario == "expired":
        cache.set("key", b"expired")
        path = next(tmp_path.glob("spiderweb-cache-*.json"))
        payload = json.loads(path.read_bytes())
        payload["expires_at"] = 0
        path.write_text(json.dumps(payload))
    context = multiprocessing.get_context("spawn")
    paused = context.Event()
    resume = context.Event()
    started = context.Event()
    finished = context.Event()
    pruner = context.Process(
        target=_file_paused_prune_worker, args=(tmp_path, scenario, paused, resume)
    )
    writer = context.Process(
        target=_file_operation_worker,
        args=(
            tmp_path,
            "refresh" if scenario == "expired" else "set",
            started,
            finished,
        ),
    )
    pruner.start()
    try:
        assert paused.wait(15)
        writer.start()
        assert started.wait(15)
        assert not finished.wait(0.2)
        resume.set()
        pruner.join(15)
        assert pruner.exitcode == 0
        assert finished.wait(15)
        writer.join(15)
        assert writer.exitcode == 0
        if scenario == "expired":
            assert cache.get("key") == b"fresh"
        else:
            assert cache.get("first") is None
            assert cache.get("second") == b"second"
        assert len(list(tmp_path.glob("spiderweb-cache-*.json"))) == 1
        assert unrelated.read_bytes() == b"keep"
        assert (tmp_path / ".spiderweb-cache.lock").exists()
    finally:
        resume.set()
        for process in (pruner, writer):
            if process.is_alive():
                process.terminate()
                process.join(15)


def test_file_symlinks_do_not_read_or_clear_targets(tmp_path):
    cache = FileCache(path=tmp_path / "cache")
    cache.set("key", b"value")
    path = next(cache.path.glob("*.json"))
    target = tmp_path / "outside"
    path.replace(target)
    path.symlink_to(target)
    assert cache.get("key") is None
    cache.clear()
    assert path.is_symlink()
    cache.delete("key")
    assert not path.exists()
    assert target.exists()


def test_database_requires_initialized_app():
    cache = DatabaseCache()
    with pytest.raises(ConfigError, match="db_session_factory"):
        cache.init_app(SimpleNamespace())
    for method, args in [
        ("get", ("key",)),
        ("set", ("key", b"value")),
        ("delete", ("key",)),
        ("clear", ()),
    ]:
        with pytest.raises(ConfigError, match="init_app"):
            getattr(cache, method)(*args)


def test_database_persistence_bounds_and_expired_cleanup(database, clock):
    cache = DatabaseCache(max_size=2)
    cache.init_app(database)
    cache.set("one", b"1")
    clock[0] += 1
    cache.set("two", b"2")
    clock[0] += 1
    cache.set("one", b"updated")
    clock[0] += 1
    cache.set("three", b"3")
    assert cache.get("two") is None
    second = DatabaseCache()
    second.init_app(database)
    assert second.get("one") == b"updated"
    cache.set("short", b"short", ttl=0.1, max_size=3)
    clock[0] += 0.1
    assert second.get("short") is None
    with database.db_session_factory() as session:
        assert len(list(session.scalars(select(CacheEntry)))) == 2
    cache.set("expired", b"expired", ttl=1, max_size=3)
    clock[0] += 1
    cache.set("only", b"only", max_size=1)
    with database.db_session_factory() as session:
        rows = list(session.scalars(select(CacheEntry)))
        assert len(rows) == 1
        assert rows[0].value == b"only"
        assert len(rows[0].key) == 64


def test_database_expired_snapshot_does_not_delete_concurrent_refresh(
    database, clock, monkeypatch
):
    reader = DatabaseCache()
    reader.init_app(database)
    writer = DatabaseCache()
    writer.init_app(database)
    writer.set("key", b"expired", ttl=1)
    writer.set("unrelated", b"keep", ttl=1)
    clock[0] += 2
    refreshed = []
    original_factory = database.db_session_factory

    def interleaved_factory():
        session = original_factory()
        original_get = session.get

        def interleaved_get(*args, **kwargs):
            entry = original_get(*args, **kwargs)
            assert entry.value == b"expired"
            assert entry.expires_at <= clock[0]
            session.expunge(entry)
            session.rollback()
            writer.set("key", b"fresh", ttl=60)
            writer.set("unrelated", b"still here", ttl=60)
            refreshed.append(True)
            return entry

        monkeypatch.setattr(session, "get", interleaved_get)
        return session

    reader.init_app(SimpleNamespace(db_session_factory=interleaved_factory))
    assert reader.get("key") is None
    assert refreshed == [True]
    assert writer.get("key") == b"fresh"
    assert writer.get("unrelated") == b"still here"
    with database.db_session_factory() as session:
        assert len(list(session.scalars(select(CacheEntry)))) == 2


def test_database_model_crud(database):
    assert CacheEntry.metadata is Base.metadata
    with database.db_session_factory() as session:
        entry = CacheEntry(
            key="a" * 64,
            value=b"\xff\x00bytes",
            expires_at=123.5,
            created_at=120.0,
            updated_at=120.5,
        )
        session.add(entry)
        session.commit()
    with database.db_session_factory() as session:
        entry = session.get(CacheEntry, "a" * 64)
        assert entry.value == b"\xff\x00bytes"
        assert entry.expires_at == 123.5
        entry.value = b"updated"
        session.commit()
        session.delete(entry)
        session.commit()
    with database.db_session_factory() as session:
        assert session.get(CacheEntry, "a" * 64) is None


def test_database_sessions_commit_close_and_rollback(database, monkeypatch):
    events = []
    real_factory = database.db_session_factory

    def factory():
        session = real_factory()
        for method in ("commit", "rollback", "close"):
            original = getattr(session, method)

            def observed(*args, _method=method, _original=original, **kwargs):
                events.append(_method)
                return _original(*args, **kwargs)

            monkeypatch.setattr(session, method, observed)
        return session

    cache = DatabaseCache()
    cache.init_app(SimpleNamespace(db_session_factory=factory))
    cache.set("key", b"value")
    assert events == ["commit", "close"]
    events.clear()
    with pytest.raises(RuntimeError, match="failure"), cache._session():
        raise RuntimeError("failure")
    assert events == ["rollback", "close"]


def test_database_threads(database):
    cache = DatabaseCache(max_size=10)
    cache.init_app(database)

    def work(number):
        cache.set(str(number), b"value")
        cache.get(str(number))

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(work, range(40)))
    with database.db_session_factory() as session:
        assert len(list(session.scalars(select(CacheEntry)))) == 10


def test_redis_options_ttl_and_clear_isolation(remote_modules):
    cache = RedisCache(host="cache", port=1234, db=2, decode_responses=True)
    assert cache.client.kwargs == {
        "host": "cache",
        "port": 1234,
        "db": 2,
        "decode_responses": False,
    }
    cache.set("../arbitrary", b"bytes", ttl=0.0011)
    key, value, milliseconds = cache.client.calls[-1]
    assert key.startswith("spiderweb:cache:")
    assert len(key) == len("spiderweb:cache:") + 64
    assert value == b"bytes"
    assert milliseconds == 2
    cache.client.set("unrelated", b"keep")
    cache.client.set("spiderweb:cache:unrelated", b"keep")
    cache.clear()
    assert cache.client.get("unrelated") == b"keep"
    assert cache.client.get("spiderweb:cache:unrelated") == b"keep"
    assert cache.get("../arbitrary") is None
    assert cache.client.scan_match == "spiderweb:cache:*"


@pytest.mark.parametrize("kind", [RedisCache, MemcachedCache])
def test_server_managed_max_size(kind, remote_modules):
    cache = kind()
    assert cache.validate_max_size(None) is None
    with pytest.raises(ConfigError, match="server"):
        cache.validate_max_size(10)
    with pytest.raises(ConfigError, match="server"):
        cache.set("key", b"value", max_size=10)
    with pytest.raises(ConfigError, match="server"):
        kind(max_size=10)
    with pytest.raises(ConfigError, match="positive"):
        cache.validate_max_size(0)


def test_memcached_options_absolute_ttl_and_namespace_clear(remote_modules, clock):
    cache = MemcachedCache(servers=["cache:11211"], behaviors={"tcp_nodelay": True})
    assert cache.client.servers == ["cache:11211"]
    assert cache.client.kwargs == {
        "binary": True,
        "behaviors": {"tcp_nodelay": True},
    }
    other = MemcachedCache()
    assert other.client.servers == ["127.0.0.1"]
    ttl = 40 * 24 * 60 * 60 + 0.5
    cache.set("key", b"long lived", ttl=ttl)
    key, payload, native_ttl = cache.client.calls[-1]
    assert native_ttl == math.ceil(clock[0] + ttl)
    assert len(key) < 250
    assert json.loads(payload)["expires_at"] == clock[0] + ttl
    assert other.get("key") == b"long lived"
    cache.client.set("unrelated", b"keep")
    old_key = key
    other.clear()
    assert cache.get("key") is None
    assert cache.client.get("unrelated") == b"keep"
    assert old_key in cache.client.data
    clock[0] += ttl
    assert cache.client.get(old_key) is not None
    clock[0] += 1
    assert cache.client.get(old_key) is None


def test_memcached_envelope_expiry_rounding_and_corruption(remote_modules, clock):
    cache = MemcachedCache()
    cache.set("key", b"value", ttl=0.1)
    key, payload, native_ttl = cache.client.calls[-1]
    assert native_ttl == 1
    clock[0] += 0.1
    assert cache.client.get(key) == payload
    assert cache.get("key") is None
    assert cache.client.get(key) == payload
    clock[0] += 1
    assert cache.client.get(key) is None
    cache.client.set(key, b"invalid")
    assert cache.get("key") is None
    assert cache.client.get(key) == b"invalid"
    cache.set("huge", b"value", ttl=1e12)
    assert cache.client.calls[-1][2] == 0
    assert cache.get("huge") == b"value"


@pytest.mark.parametrize("payload", [b"[]", b"null", b"42", b"true", b'"scalar"'])
def test_memcached_non_object_envelopes_are_misses(remote_modules, payload):
    cache = MemcachedCache()
    cache.set("key", b"value")
    key = cache.client.calls[-1][0]
    cache.client.set(key, payload)
    assert cache.get("key") is None
    assert cache.client.get(key) == payload


@pytest.mark.parametrize("scenario", ["expired", "corrupt"])
def test_memcached_stale_read_preserves_concurrent_refresh(
    remote_modules, clock, monkeypatch, scenario
):
    reader = MemcachedCache()
    writer = MemcachedCache()
    writer.set("key", b"old", ttl=0.5)
    entry_key = writer.client.calls[-1][0]
    if scenario == "expired":
        clock[0] += 0.5
    else:
        writer.client.set(entry_key, b"invalid")
    original_get = reader.client.get

    def interleaved_get(key):
        snapshot = original_get(key)
        if key == entry_key:
            assert snapshot is not None
            writer.set("key", b"fresh")
        return snapshot

    monkeypatch.setattr(reader.client, "get", interleaved_get)
    assert reader.get("key") is None
    assert writer.get("key") == b"fresh"


@pytest.mark.parametrize("kind", [RedisCache, MemcachedCache])
def test_remote_rejected_storage_raises(kind, remote_modules, monkeypatch):
    cache = kind()
    cache.set("existing", b"value")
    monkeypatch.setattr(cache.client, "set", lambda *args, **kwargs: False)
    with pytest.raises(RuntimeError, match="store"):
        cache.set("new", b"value")


def test_memcached_rejected_namespace_operations_raise(remote_modules, monkeypatch):
    cache = MemcachedCache()
    with monkeypatch.context() as patch:
        patch.setattr(cache.client, "add", lambda *args, **kwargs: False)
        with pytest.raises(RuntimeError, match="initialize"):
            cache.set("key", b"value")
    cache.client.set(cache._generation_key, b"corrupt")
    monkeypatch.setattr(cache.client, "set", lambda *args, **kwargs: False)
    with pytest.raises(RuntimeError, match="repair"):
        cache.set("key", b"value")
    with pytest.raises(RuntimeError, match="clear"):
        cache.clear()


def test_memcached_generation_add_race_uses_winning_token(remote_modules, monkeypatch):
    cache = MemcachedCache()
    winning_token = b"a" * 32

    def concurrent_add(key, value, time=0):
        cache.client.set(key, winning_token, time=time)
        return False

    monkeypatch.setattr(cache.client, "add", concurrent_add)
    cache.set("key", b"value")
    assert ":" + winning_token.decode() + ":" in cache.client.calls[-1][0]
    assert cache.get("key") == b"value"


def test_memcached_generation_eviction_and_corruption(remote_modules):
    cache = MemcachedCache()
    cache.set("key", b"value")
    cache.client.delete(cache._generation_key)
    assert cache.get("key") is None
    cache.client.set(cache._generation_key, b"not-a-token")
    cache.set("new", b"new")
    assert cache.get("new") == b"new"


def test_memcached_synchronizes_client_calls(remote_modules, monkeypatch):
    cache = MemcachedCache()
    calls = []
    lock = threading.Lock()
    for method in ("get", "set", "add", "delete"):
        original = getattr(cache.client, method)

        def synchronized(*args, _original=original, **kwargs):
            assert cache._lock._is_owned()
            with lock:
                calls.append(_original.__name__)
            return _original(*args, **kwargs)

        monkeypatch.setattr(cache.client, method, synchronized)

    def work(number):
        cache.set(str(number), b"value")
        cache.get(str(number))
        cache.delete(str(number))

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(work, range(30)))
    cache.clear()
    assert calls


@pytest.mark.parametrize(
    ("kind", "module", "extra"),
    [(RedisCache, "redis", "redis"), (MemcachedCache, "pylibmc", "memcached")],
)
def test_optional_dependency_errors(kind, module, extra, monkeypatch):
    real_import = importlib.import_module

    def absent(name, *args, **kwargs):
        if name == module:
            raise ModuleNotFoundError(module)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", absent)
    with pytest.raises(ConfigError, match=rf"spiderweb-framework\[{extra}\]"):
        kind()


def test_module_import_does_not_load_optional_dependencies(monkeypatch, tmp_path):
    real_import = builtins.__import__
    imports = []

    def guarded(name, *args, **kwargs):
        if name.split(".")[0] in {"redis", "pylibmc"}:
            imports.append(name)
            raise ModuleNotFoundError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    source_path = Path(sys.modules["spiderweb.cache_backends"].__file__)
    spec = importlib.util.spec_from_file_location(
        "isolated_cache_backends", source_path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.InMemoryCache().set("key", b"bytes")
    module.FileCache(path=tmp_path).set("key", b"bytes")
    module.DatabaseCache()
    assert imports == []
