import asyncio
import gzip
import json
from io import BytesIO
from types import SimpleNamespace
from wsgiref.util import setup_testing_defaults

import httpx
import pytest

from spiderweb import SpiderwebRouter
from spiderweb.cache import DatabaseCache, FileCache, InMemoryCache
from spiderweb.exceptions import ConfigError
from spiderweb.middleware.base import SpiderwebMiddleware
from spiderweb.response import (
    FileResponse,
    HttpResponse,
    JsonResponse,
    TemplateResponse,
)
from spiderweb.tests.helpers import StartResponse


@pytest.fixture
def app(tmp_path):
    router = SpiderwebRouter(db=str(tmp_path / "cache-tests.db"))
    router.create_tables()
    yield router
    router.db_engine.dispose()


def request(app, path="/", method="GET", query="", **headers):
    environ = {}
    setup_testing_defaults(environ)
    environ.update(
        PATH_INFO=path,
        REQUEST_METHOD=method,
        QUERY_STRING=query,
        HTTP_USER_AGENT="cache-tests",
        REMOTE_ADDR="127.0.0.1",
    )
    environ.update(headers)
    start = StartResponse()
    return b"".join(app(environ, start)), start


@pytest.mark.parametrize("options", [None, {}, {"ttl": 120, "max_size": 10}])
def test_decorator_forms_cache_and_preserve_metadata(app, options):
    called = []

    def index(request):
        called.append(True)
        return HttpResponse("hello")

    index.csrf_exempt = True
    cached = app.cache(index) if options is None else app.cache(**options)(index)
    app.route("/")(cached)
    assert cached.__name__ == "index"
    assert cached.csrf_exempt
    assert request(app)[0] == request(app)[0] == b"hello"
    assert len(called) == 1


def test_expiry_and_zero_ttl(app, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("spiderweb.cache_backends.time.time", lambda: now[0])
    calls = []

    @app.route("/")
    @app.cache(ttl=5)
    def index(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app)[0] == request(app)[0] == b"1"
    now[0] += 5
    assert request(app)[0] == b"2"

    @app.route("/uncached")
    @app.cache(ttl=0)
    def uncached(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app, "/uncached")[0] != request(app, "/uncached")[0]


@pytest.mark.parametrize("backend_type", [InMemoryCache, FileCache, DatabaseCache])
def test_backend_selection_and_persistence(tmp_path, backend_type):
    options = {"path": tmp_path / "files"} if backend_type is FileCache else {}
    backend = backend_type(**options)
    router = SpiderwebRouter(cache=backend, db=str(tmp_path / "cache.db"))
    router.create_tables()
    assert router.cache_backend is backend
    calls = []

    @router.route("/")
    @router.cache
    def index(request):
        calls.append(True)
        return HttpResponse("cached")

    assert request(router)[0] == request(router)[0] == b"cached"
    assert len(calls) == 1
    router.cache_backend.clear()
    assert request(router)[0] == b"cached"
    assert len(calls) == 2
    router.db_engine.dispose()


def test_cache_keys_isolate_request_variants(app):
    calls = []

    @app.route("/<str:value>", allowed_methods=["GET", "HEAD"])
    @app.cache
    def index(request, value):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    variants = [
        {"path": "/a"},
        {"path": "/b"},
        {"path": "/a", "query": "page=1"},
        {"path": "/a", "query": "page=2"},
        {"path": "/a", "HTTP_HOST": "another-host"},
        {"path": "/a", "HTTP_ACCEPT_LANGUAGE": "fr"},
        {"path": "/a", "HTTP_ACCEPT_LANGUAGE": "en"},
        {"path": "/a", "method": "HEAD"},
        {"path": "/a", "wsgi.url_scheme": "https"},
        {"path": "/a", "SCRIPT_NAME": "/mounted"},
        {"path": "/a", "REMOTE_ADDR": "127.0.0.2"},
    ]
    for variant in variants:
        first = request(app, **variant)[0]
        assert request(app, **variant)[0] == first
    assert len(calls) == len(variants)


@pytest.mark.parametrize(
    "headers",
    [
        {"HTTP_COOKIE": "session=secret"},
        {"HTTP_AUTHORIZATION": "Bearer secret"},
        {"HTTP_CACHE_CONTROL": "no-cache"},
        {"HTTP_CACHE_CONTROL": "no-store"},
        {"HTTP_PRAGMA": "no-cache"},
    ],
)
def test_private_request_bypasses_cache(app, headers):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app, **headers)[0] != request(app, **headers)[0]
    assert request(app)[0] == request(app)[0]
    assert len(calls) == 3


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_unsafe_methods_always_execute(app, method):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app, method=method)[0] != request(app, method=method)[0]
    assert len(calls) == 2


@pytest.mark.parametrize(
    "headers,status",
    [
        ({"Cache-Control": "private"}, 200),
        ({"Cache-Control": "no-store"}, 200),
        ({"Cache-Control": "no-cache"}, 200),
        ({"Vary": "*"}, 200),
        ({"Vary": "Accept, *"}, 200),
        ({"Vary": ["Accept", "*"]}, 200),
        ({"Set-Cookie": ["token=secret"]}, 200),
        ({}, 201),
        ({}, 302),
        ({}, 404),
        ({}, 500),
    ],
)
def test_uncacheable_responses(app, headers, status):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(str(len(calls)), headers=headers, status_code=status)

    assert request(app)[0] != request(app)[0]
    assert len(calls) == 2


def test_sessions_and_authenticated_users_bypass(app):
    class PrivateMiddleware(SpiderwebMiddleware):
        def process_request(self, request):
            request.user = SimpleNamespace(is_authenticated=True)

    app.middleware = [PrivateMiddleware(app)]
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app)[0] != request(app)[0]
    app.middleware = []
    assert request(app)[0] == request(app)[0]
    assert len(calls) == 3


def test_session_mutation_in_view_is_not_cached(app):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        request.SESSION["secret"] = len(calls)
        return HttpResponse(str(len(calls)))

    assert request(app)[0] != request(app)[0]


def test_middleware_mutation_does_not_poison_snapshot(app):
    calls = []
    processed = []

    class ChangingMiddleware(SpiderwebMiddleware):
        def process_response(self, request, response):
            processed.append(True)
            response.headers["X-Request"] = str(len(processed))
            response.body += str(len(processed))

    app.middleware = [ChangingMiddleware(app)]

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse("body")

    first, first_start = request(app)
    second, second_start = request(app)
    assert first == b"body1"
    assert second == b"body2"
    assert dict(first_start.headers)["x-request"] == "1"
    assert dict(second_start.headers)["x-request"] == "2"
    assert len(calls) == 1


def test_middleware_privacy_directive_prevents_storage(app):
    calls = []

    class PrivateMiddleware(SpiderwebMiddleware):
        def process_response(self, request, response):
            response.set_cookie("token", "private")

    app.middleware = [PrivateMiddleware(app)]

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app)[0] != request(app)[0]


@pytest.mark.parametrize("kind", ["json", "template", "file"])
def test_response_types(app, tmp_path, kind):
    calls = []
    filename = tmp_path / "hello.txt"
    filename.write_text("hello")

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        if kind == "json":
            return JsonResponse(data={"value": "hello"})
        if kind == "template":
            return TemplateResponse(
                request,
                template_string="{{ value }} {{ request.path }}",
                context={"value": "hello"},
            )
        return FileResponse(str(filename))

    assert request(app)[0] == request(app)[0]
    assert len(calls) == 1


def test_template_request_is_fresh_and_context_not_mutated(app):
    calls = []
    processed = []

    class ContextMiddleware(SpiderwebMiddleware):
        def process_request(self, request):
            processed.append(True)
            request.current = len(processed)

        def process_response(self, request, response):
            response.context["values"].append(request.current)

    app.middleware = [ContextMiddleware(app)]

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return TemplateResponse(
            request,
            template_string="{{ request.current }}:{{ values }}",
            context={"values": []},
        )

    assert request(app)[0] == b"1:[1]"
    assert request(app)[0] == b"2:[2]"
    assert len(calls) == 1


def test_unserializable_response_is_bypassed(app):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return TemplateResponse(
            request, template_string="{{ value }}", context={"value": object()}
        )

    request(app)
    request(app)
    assert len(calls) == 2


def test_gzip_is_applied_once_on_every_hit(app):
    from spiderweb.middleware.gzip import GzipMiddleware

    app.middleware = [GzipMiddleware(app)]
    app.gzip_minimum_response_length = 1
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse("hello" * 200)

    for _ in range(2):
        body, start = request(app, HTTP_ACCEPT_ENCODING="gzip")
        assert gzip.decompress(body) == b"hello" * 200
        assert dict(start.headers)["content-encoding"] == "gzip"
    assert len(calls) == 1


def test_exceptions_and_render_failures_are_not_cached(app):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        raise ValueError("boom")

    assert request(app)[1].status.startswith("500")
    assert request(app)[1].status.startswith("500")
    assert len(calls) == 2


@pytest.mark.parametrize("ttl", [-1, True, "60", float("nan"), float("inf")])
def test_invalid_ttl_is_rejected(app, ttl):
    with pytest.raises(ConfigError):
        app.cache(ttl=ttl)


@pytest.mark.parametrize("max_size", [0, -1, True, "10", 1.5])
def test_invalid_max_size_is_rejected(app, max_size):
    with pytest.raises(ConfigError):
        app.cache(max_size=max_size)


def test_invalid_backend_rejected(tmp_path):
    with pytest.raises(ConfigError):
        SpiderwebRouter(cache="memory", db=str(tmp_path / "invalid.db"))


def test_router_default_cache_limits_entries_and_payload_bytes(app):
    cache = app.cache_backend
    assert cache.max_size == 1024
    assert cache.max_bytes == 16 * 1024 * 1024
    for number in range(cache.max_size + 1):
        cache.set(str(number), b"entry")
    assert cache.get("0") is None
    assert cache.get("1") == b"entry"
    assert cache.get(str(cache.max_size)) == b"entry"

    payload = bytes(cache.max_bytes // 2)
    cache.set("one", payload)
    cache.set("two", payload)
    assert cache.get("1") is None
    cache.set("three", payload)
    assert cache.get("one") is None
    assert cache.get("two") == payload
    assert cache.get("three") == payload


def test_ttl_precedence(tmp_path):
    backend = InMemoryCache(ttl=120)
    app = SpiderwebRouter(
        cache=backend, cache_ttl=0, db=str(tmp_path / "precedence.db")
    )
    calls = []

    @app.route("/")
    @app.cache
    def uncached(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    @app.route("/cached")
    @app.cache(ttl=30)
    def cached(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app)[0] != request(app)[0]
    assert request(app, "/cached")[0] == request(app, "/cached")[0]
    assert len(calls) == 3
    app.db_engine.dispose()


def test_backend_failures_fail_open(app, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise OSError("cache unavailable")

    calls = []
    monkeypatch.setattr(app.cache_backend, "get", fail)
    monkeypatch.setattr(app.cache_backend, "set", fail)

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse("ok")

    assert request(app)[0] == request(app)[0] == b"ok"
    assert len(calls) == 2
    assert "cache" in caplog.text.lower()


def test_corrupt_cached_payload_is_a_miss(app, monkeypatch):
    monkeypatch.setattr(app.cache_backend, "get", lambda key: b"not json")

    @app.route("/")
    @app.cache
    def index(request):
        return HttpResponse("ok")

    assert request(app)[0] == b"ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("async_view", [True, False])
async def test_asgi_caching_preserves_sync_and_async_dispatch(app, async_view):
    calls = []
    processed = []

    class AsyncMiddleware(SpiderwebMiddleware):
        async def process_response(self, request, response):
            processed.append(True)
            response.headers["X-Count"] = str(len(processed))

    app.middleware = [AsyncMiddleware(app)]

    def sync_index(request):
        calls.append(True)
        return HttpResponse("hello")

    async def async_index(request):
        await asyncio.sleep(0)
        return sync_index(request)

    app.route("/")(app.cache(async_index if async_view else sync_index))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://testserver"
    ) as client:
        first = await client.get("/")
        second = await client.get("/")
    assert first.text == second.text == "hello"
    assert first.headers["x-count"] == "1"
    assert second.headers["x-count"] == "2"
    assert len(calls) == 1


def test_async_view_can_be_cached_in_wsgi(app):
    calls = []

    @app.route("/")
    @app.cache
    async def index(request):
        calls.append(True)
        return JsonResponse(data={"count": len(calls)})

    assert json.loads(request(app)[0]) == {"count": 1}
    assert json.loads(request(app)[0]) == {"count": 1}
    assert len(calls) == 1


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_request_with_body_is_not_cached(app, method):
    @app.route("/")
    @app.cache
    def index(request):
        return HttpResponse(request.content)

    body, _ = request(
        app,
        method=method,
        CONTENT_LENGTH="5",
        CONTENT_TYPE="text/plain",
        **{"wsgi.input": BytesIO(b"hello")},
    )
    assert body == b"hello"


def test_vary_header_and_private_cache_control_whitespace(app):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(
            str(len(calls)), headers={"Cache-Control": 'private = "X-User"'}
        )

    assert request(app)[0] != request(app)[0]


def test_route_max_size_evicts_cached_entries(app):
    calls = []

    @app.route("/<str:value>")
    @app.cache(max_size=1)
    def index(request, value):
        calls.append(value)
        return HttpResponse(value)

    assert request(app, "/one")[0] == request(app, "/one")[0] == b"one"
    request(app, "/two")
    request(app, "/one")
    assert calls == ["one", "two", "one"]


def test_render_failure_does_not_store_template(app):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return TemplateResponse(request, "missing-cache-template.html")

    request(app)
    request(app)
    assert len(calls) == 2


def test_private_sessions_do_not_replay_cached_public_response(app):
    from spiderweb.db import Base
    from spiderweb.middleware.sessions import SessionMiddleware

    Base.metadata.create_all(app.db_engine)
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(str(len(calls)))

    assert request(app)[0] == request(app)[0] == b"1"
    app.middleware = [SessionMiddleware(app)]
    first, first_start = request(app)
    second, second_start = request(app)
    assert first == b"1"
    assert second == b"1"
    cookies = [
        next(value for key, value in start.headers if key.lower() == "set-cookie")
        for start in (first_start, second_start)
    ]
    assert cookies[0] != cookies[1]
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_async_cache_io_does_not_run_on_event_loop(app, monkeypatch):
    import threading

    loop_thread = threading.get_ident()
    get = app.cache_backend.get
    set_value = app.cache_backend.set
    threads = []

    def tracked_get(*args, **kwargs):
        threads.append(threading.get_ident())
        return get(*args, **kwargs)

    def tracked_set(*args, **kwargs):
        threads.append(threading.get_ident())
        return set_value(*args, **kwargs)

    monkeypatch.setattr(app.cache_backend, "get", tracked_get)
    monkeypatch.setattr(app.cache_backend, "set", tracked_set)

    @app.route("/")
    @app.cache
    async def index(request):
        assert threading.get_ident() == loop_thread
        return HttpResponse("hello")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/")).text == "hello"
        assert (await client.get("/")).text == "hello"
    assert len(threads) == 3
    assert loop_thread not in threads


@pytest.mark.parametrize("field", ["REMOTE_USER", "AUTH_TYPE"])
def test_server_authenticated_requests_bypass_cache(app, field):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return HttpResponse(request.environ.get(field, "anonymous"))

    assert request(app, **{field: "alice"})[0] == b"alice"
    assert request(app, **{field: "bob"})[0] == b"bob"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "context,template,expected",
    [
        ({"values": {1: "present"}}, "{{ values[1] }}", b"present"),
        ({"values": ("one", "two")}, "{{ values }}", b"(&#39;one&#39;, &#39;two&#39;)"),
    ],
)
def test_lossy_template_context_bypasses_cache(app, context, template, expected):
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        return TemplateResponse(request, template_string=template, context=context)

    assert request(app)[0] == expected
    assert request(app)[0] == expected
    assert len(calls) == 2


@pytest.mark.parametrize("kind", ["json", "file", "http"])
def test_cache_hits_preserve_explicit_response_headers(app, tmp_path, kind):
    filename = tmp_path / "file.txt"
    filename.write_text("file")
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(True)
        if kind == "json":
            response = JsonResponse(data={"test": True})
        elif kind == "file":
            response = FileResponse(str(filename))
        else:
            response = HttpResponse("test")
        response.headers["Content-Type"] = "application/vendor-specific"
        response.headers["Server"] = "Custom server"
        return response

    for _ in range(2):
        _, start = request(app)
        headers = dict(start.headers)
        assert headers["content-type"] == "application/vendor-specific"
        assert headers["server"] == "Custom server"
    assert len(calls) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"template_string": 42},
        {"template_path": ["invalid"]},
        {"context": ["invalid"]},
        {"headers": {"content_type": [None]}},
        {"headers": {"content_type": {"invalid": "header"}}},
        {"filename": 42, "kind": "file"},
        {"body": {"invalid": "body"}, "kind": "http"},
        {"status_code": "200"},
    ],
)
def test_structurally_corrupt_cache_records_are_deleted(app, monkeypatch, changes):
    record = {
        "kind": "template",
        "body": None,
        "data": None,
        "context": {},
        "status_code": 200,
        "headers": {"content_type": "text/html"},
        "template_string": "cached",
        "template_path": None,
    }
    record.update(changes)
    payload = json.dumps(record).encode()
    deleted = []
    monkeypatch.setattr(app.cache_backend, "get", lambda key: payload)
    monkeypatch.setattr(app.cache_backend, "delete", deleted.append)

    @app.route("/")
    @app.cache
    def index(request):
        return HttpResponse("healthy")

    assert request(app)[0] == b"healthy"
    assert len(deleted) == 1
