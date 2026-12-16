import sys
from types import SimpleNamespace

import pytest

from spiderweb.cache_backends import MemcachedCache


@pytest.fixture(params=["stub", "pylibmc"])
def codec(request, monkeypatch):
    if request.param == "pylibmc":
        module = pytest.importorskip("pylibmc")
    else:

        class Client:
            def __init__(self, servers, binary):
                pass

            def serialize(self, value):
                pytest.fail("Unexpected default serializer")

            def deserialize(self, value, flags):
                pytest.fail("Unexpected default deserializer")

        module = SimpleNamespace(Client=Client, CacheMiss=LookupError)
        monkeypatch.setitem(sys.modules, "pylibmc", module)
    return MemcachedCache().client, module.CacheMiss


def test_memcached_raw_bytes(codec):
    client, _ = codec
    for value in (b"", b"\x00\xff", b"a" * 32):
        assert client.serialize(value) == (value, 0)
        assert client.deserialize(value, 0) == value
    with pytest.raises(TypeError):
        client.serialize({"foreign": True})


def test_memcached_rejects_foreign_values(codec):
    client, cache_miss = codec
    for flags in (1, 2, 3, 4, 8, 16, 0xFFFFFFFF):
        with pytest.raises(cache_miss):
            client.deserialize(b"foreign", flags)
    with pytest.raises(cache_miss):
        client.deserialize("foreign", 0)
