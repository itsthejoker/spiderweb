import re
from datetime import datetime, timedelta
from io import BytesIO
from wsgiref.util import setup_testing_defaults

import httpx
import pytest
import pytest_asyncio

from spiderweb import HttpResponse, SpiderwebRouter, StartupErrors
from spiderweb.decorators import csrf_exempt
from spiderweb.exceptions import CSRFError
from spiderweb.tests.helpers import RequestFactory, StartResponse


@pytest.fixture
def csrf_app(tmp_path):
    app = SpiderwebRouter(
        db=str(tmp_path / "csrf.db"),
        middleware=[
            "spiderweb.middleware.sessions.SessionMiddleware",
            "spiderweb.middleware.csrf.CSRFMiddleware",
        ],
        csrf_trusted_origins=[
            "https://trusted.example",
            "https://*.partners.example",
            "http://localhost:8000",
            "https://[::1]:8443",
        ],
    )
    app.create_tables()
    yield app
    app.db_engine.dispose()


@pytest.mark.parametrize(
    "origin",
    [
        "https://trusted.example.attacker.invalid",
        "https://trusted.example:443.attacker.invalid",
        "https://trusted.example@attacker.invalid",
        "https://attacker.invalid@trusted.example",
        "https://trusted.example\\@attacker.invalid",
        "https://trusted.example/attacker.invalid",
        "https://trusted.example/",
        "https://trusted.example?",
        "https://trusted.example#",
        "https://trusted.example:444",
        "http://trusted.example",
        "https://trusted.example:",
        "https://trusted.example:invalid",
        "https://trusted.example:65536",
        "https://trusted.example:-1",
        "https://trusted.example%2eattacker.invalid",
        "https://trusted.example\n.attacker.invalid",
        "https://trusted.example\t",
        " https://trusted.example",
        "https://trusted.example\x00",
        "https://trusted.example https://attacker.invalid",
        "https://trusted.example,https://attacker.invalid",
        "https://trusted.example.",
        "https://trusted..example",
        "https://-trusted.example",
        "https://trusted_.example",
        "https://*.partners.example",
        "https://partners.example",
        "https://notpartners.example",
        "https://one.partners.example.attacker.invalid",
        "https://one.partners.example:444",
        "http://one.partners.example",
        "http://localhost",
        "https://localhost:8000",
        "https://[::1]:8443.attacker.invalid",
        "https://[::1]attacker.invalid:8443",
        "https://[::1%25lo]:8443",
        "https://[::2]:8443",
        "https://[::1]",
        "https://[invalid]:8443",
        "https://",
        "//trusted.example",
        "trusted.example",
        "null",
        "",
    ],
)
def test_untrusted_origins_do_not_match(csrf_app, origin):
    request = RequestFactory.create_request(headers={"HTTP_ORIGIN": origin})

    assert csrf_app.middleware[1].is_trusted_origin(request) is False


@pytest.mark.parametrize(
    "origin",
    [
        "https://trusted.example",
        "https://trusted.example:443",
        "HTTPS://TRUSTED.EXAMPLE",
        "https://one.partners.example",
        "https://one.two.partners.example:443",
        "http://localhost:8000",
        "https://[::1]:8443",
        "https://[0:0:0:0:0:0:0:1]:8443",
    ],
)
def test_complete_trusted_origins_match(csrf_app, origin):
    request = RequestFactory.create_request(headers={"HTTP_ORIGIN": origin})

    assert csrf_app.middleware[1].is_trusted_origin(request) is True


@pytest.mark.parametrize("origin", [None, "", "null", "https://attacker.invalid"])
def test_host_and_referer_cannot_substitute_for_origin(csrf_app, origin):
    headers = {
        "HTTP_HOST": "https://trusted.example",
        "HTTP_REFERER": "https://trusted.example",
        "HTTP_REFERRER": "https://trusted.example",
    }
    if origin is not None:
        headers["HTTP_ORIGIN"] = origin
    request = RequestFactory.create_request(headers=headers)

    assert csrf_app.middleware[1].is_trusted_origin(request) is False


@pytest.mark.parametrize(
    "origins",
    [
        "https://trusted.example",
        False,
        42,
        [None],
        [42],
        [re.compile(r"https://trusted\.example")],
        ["trusted.example"],
        ["https://trusted.example/"],
        ["https://trusted.example?"],
        ["https://trusted.example#"],
        ["https://user@trusted.example"],
        ["https://trusted.example:bad"],
        ["https://trusted.example:65536"],
        ["https://trusted.example:"],
        ["https://trusted.example\n"],
        ["https://[::1]suffix"],
        ["https://[invalid]"],
        ["https://*.127.0.0.1"],
        ["https://*"],
        ["https://trusted.*.example"],
        ["https://*trusted.example"],
        ["https://trusted..example"],
        ["https://-trusted.example"],
        ["https://trusted_.example"],
        ["null"],
        ["file://trusted.example"],
    ],
)
def test_invalid_trusted_origin_configuration_fails_startup(tmp_path, origins):
    with pytest.raises(StartupErrors):
        SpiderwebRouter(
            db=str(tmp_path / "csrf.db"),
            middleware=[
                "spiderweb.middleware.sessions.SessionMiddleware",
                "spiderweb.middleware.csrf.CSRFMiddleware",
            ],
            csrf_trusted_origins=origins,
        )


@pytest.mark.parametrize(
    ("configured", "origin"),
    [
        (("HTTPS://TRUSTED.EXAMPLE:443",), "https://trusted.example"),
        (["http://trusted.example:80"], "http://trusted.example"),
        (["https://127.0.0.1"], "https://127.0.0.1:443"),
        (["https://[0:0:0:0:0:0:0:1]"], "https://[::1]:443"),
    ],
)
def test_configured_origins_are_normalized(tmp_path, configured, origin):
    app = SpiderwebRouter(
        db=str(tmp_path / "csrf.db"),
        middleware=[
            "spiderweb.middleware.sessions.SessionMiddleware",
            "spiderweb.middleware.csrf.CSRFMiddleware",
        ],
        csrf_trusted_origins=configured,
    )
    request = RequestFactory.create_request(headers={"HTTP_ORIGIN": origin})

    assert app.middleware[1].is_trusted_origin(request) is True
    app.db_engine.dispose()


@pytest_asyncio.fixture(params=["wsgi", "asgi"])
async def csrf_client(csrf_app, request):
    methods = [
        "GET",
        "HEAD",
        "OPTIONS",
        "TRACE",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "PROPFIND",
    ]
    calls = []

    @csrf_app.route("/", allowed_methods=methods)
    def protected_view(request):
        calls.append(request.method)
        return HttpResponse("accepted")

    @csrf_app.route("/exempt", allowed_methods=methods)
    @csrf_exempt
    def exempt_view(request):
        calls.append(request.method)
        return HttpResponse("accepted")

    if request.param == "wsgi":
        environ = {}
        setup_testing_defaults(environ)
        environ.update(
            HTTP_HOST="app.example",
            HTTP_USER_AGENT="test-client",
            REMOTE_ADDR="127.0.0.1",
        )
        start_response = StartResponse()
        b"".join(csrf_app(environ, start_response))
        response_headers = start_response.get_headers()
        cookie = response_headers["set-cookie"].split(";", 1)[0]
        valid_token = response_headers["x-csrf-token"]
        client = None
    else:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=csrf_app.asgi_app),
            base_url="http://app.example",
            headers={"User-Agent": "test-client"},
        )
        response = await client.get("/")
        valid_token = response.headers["x-csrf-token"]

    async def send(
        *,
        headers=None,
        token="valid",
        method="POST",
        scheme="http",
        host="app.example",
        path="/",
        token_source="header",
    ):
        outgoing_headers = dict(headers or {})
        supplied_token = valid_token if token == "valid" else token
        if token in {"expired", "wrong-session"}:
            timestamp, session_key = csrf_app.decrypt(valid_token).split("::")
            if token == "expired":
                timestamp = (datetime.now() - timedelta(hours=2)).isoformat()
            else:
                session_key = "another-session"
            supplied_token = csrf_app.encrypt(f"{timestamp}::{session_key}").decode()
        body = b""
        if supplied_token is not None:
            if token_source == "header":
                outgoing_headers["X-CSRF-Token"] = supplied_token
            else:
                body = f"csrf_token={supplied_token}".encode()
                outgoing_headers["Content-Type"] = "application/x-www-form-urlencoded"
        calls.clear()
        if client is None:
            current_environ = environ.copy()
            current_environ.update(
                {
                    "REQUEST_METHOD": method,
                    "PATH_INFO": path,
                    "HTTP_HOST": host,
                    "HTTP_COOKIE": cookie,
                    "CONTENT_LENGTH": str(len(body)),
                    "wsgi.url_scheme": scheme,
                    "wsgi.input": BytesIO(body),
                }
            )
            for name, value in outgoing_headers.items():
                key = name.upper().replace("-", "_")
                if key != "CONTENT_TYPE":
                    key = f"HTTP_{key}"
                current_environ[key] = value
            b"".join(csrf_app(current_environ, start_response))
            status = int(start_response.status.split()[0])
        else:
            url = f"{scheme}://{host}{path}"
            try:
                response = await client.request(
                    method, url, headers=outgoing_headers, content=body
                )
            except CSRFError:
                status = 403
            else:
                status = response.status_code
        assert calls == ([method] if status == 200 else [])
        return status

    try:
        yield send
    finally:
        if client is not None:
            await client.aclose()


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "PROPFIND"])
@pytest.mark.parametrize(
    "token", [None, "invalid", "expired", "wrong-session", "valid"]
)
@pytest.mark.parametrize("origin", ["http://app.example", "https://trusted.example"])
@pytest.mark.asyncio
async def test_same_and_trusted_origins_require_valid_tokens(
    csrf_client, method, token, origin
):
    status = await csrf_client(method=method, token=token, headers={"Origin": origin})
    assert status == (200 if token == "valid" else 403)


@pytest.mark.parametrize(
    ("scheme", "origin", "accepted"),
    [
        ("http", "http://app.example", True),
        ("http", "HTTP://APP.EXAMPLE:80", True),
        ("https", "https://app.example:443", True),
        ("https", "https://trusted.example", True),
        ("https", "https://one.two.partners.example:443", True),
        ("https", "https://[::1]:8443", True),
        ("http", "http://localhost:8000", True),
        ("http", "https://app.example", False),
        ("https", "http://app.example", False),
        ("https", "https://app.example:444", False),
        ("https", "https://app.example.attacker.invalid", False),
        ("https", "https://trusted.example.attacker.invalid", False),
        ("https", "https://trusted.example@attacker.invalid", False),
        ("https", "https://partners.example", False),
        ("https", "https://one.partners.example.attacker.invalid", False),
        ("http", "https://trusted.example:444", False),
        ("http", "http://trusted.example", False),
        ("http", "http://app.example/", False),
        ("http", "http://app.example?", False),
        ("http", "null", False),
        ("http", "", False),
    ],
)
@pytest.mark.asyncio
async def test_origin_must_match_even_with_valid_token(
    csrf_client, scheme, origin, accepted
):
    status = await csrf_client(scheme=scheme, headers={"Origin": origin})
    assert status == (200 if accepted else 403)


@pytest.mark.parametrize(
    ("referer", "accepted"),
    [
        ("https://app.example", True),
        ("https://APP.EXAMPLE:443/form?next=%2F#section", True),
        ("https://trusted.example/form?next=%2F", True),
        ("https://one.partners.example/form", True),
        ("https://[::1]:8443/form", True),
        ("http://app.example/form", False),
        ("http://localhost:8000/form", False),
        ("https://app.example:444/form", False),
        ("https://app.example.attacker.invalid/form", False),
        ("https://trusted.example@attacker.invalid/form", False),
        ("https://attacker.invalid@app.example/form", False),
        ("https://app.example\\@attacker.invalid/form", False),
        ("https://app.example\n/form", False),
        ("https://app.example:/form", False),
        ("https://[invalid]/form", False),
        ("//app.example/form", False),
        ("null", False),
        ("", False),
        (None, False),
    ],
)
@pytest.mark.asyncio
async def test_https_referer_fallback(csrf_client, referer, accepted):
    headers = {} if referer is None else {"Referer": referer}
    status = await csrf_client(scheme="https", headers=headers)
    assert status == (200 if accepted else 403)


@pytest.mark.parametrize(
    "token", [None, "invalid", "expired", "wrong-session", "valid"]
)
@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.asyncio
async def test_missing_origin_still_requires_valid_token(csrf_client, token, scheme):
    status = await csrf_client(
        scheme=scheme, token=token, headers={"Referer": "https://app.example/form"}
    )
    assert status == (200 if token == "valid" else 403)


@pytest.mark.parametrize("origin", ["https://app.example", "https://trusted.example"])
@pytest.mark.asyncio
async def test_valid_origin_takes_precedence_over_bad_referer(csrf_client, origin):
    assert (
        await csrf_client(
            scheme="https",
            headers={"Origin": origin, "Referer": "https://attacker.invalid/form"},
        )
        == 200
    )


@pytest.mark.parametrize("origin", ["", "null", "https://attacker.invalid"])
@pytest.mark.asyncio
async def test_bad_origin_cannot_fall_back_to_good_referer(csrf_client, origin):
    assert (
        await csrf_client(
            scheme="https",
            headers={"Origin": origin, "Referer": "https://app.example/form"},
        )
        == 403
    )


@pytest.mark.asyncio
async def test_http_without_origin_only_requires_token(csrf_client):
    assert await csrf_client() == 200
    assert await csrf_client(headers={"Referer": "https://attacker.invalid"}) == 200


@pytest.mark.parametrize("token_source", ["header", "form"])
@pytest.mark.asyncio
async def test_existing_token_sources_remain_supported(csrf_client, token_source):
    assert (
        await csrf_client(
            headers={"Origin": "http://app.example"}, token_source=token_source
        )
        == 200
    )


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "TRACE"])
@pytest.mark.asyncio
async def test_safe_methods_skip_origin_and_token_checks(csrf_client, method):
    assert (
        await csrf_client(
            method=method, token=None, scheme="https", headers={"Origin": "null"}
        )
        == 200
    )


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "PROPFIND"])
@pytest.mark.asyncio
async def test_explicit_exemption_skips_origin_and_token_checks(csrf_client, method):
    assert (
        await csrf_client(
            method=method,
            token=None,
            scheme="https",
            path="/exempt",
            headers={"Origin": "null"},
        )
        == 200
    )


@pytest.mark.parametrize(
    ("scheme", "host", "origin", "accepted"),
    [
        ("http", "app.example", "http://app.example:80", True),
        ("https", "APP.EXAMPLE:443", "https://app.example", True),
        ("https", "app.example:8443", "https://app.example:8443", True),
        ("https", "app.example:8443", "https://app.example", False),
        ("https", "app.example:8443", "http://app.example:8443", False),
        ("https", "127.0.0.1", "https://127.0.0.1:443", True),
        ("https", "[::1]:8443", "https://[0:0:0:0:0:0:0:1]:8443", True),
        ("https", "app.example:", "https://app.example", False),
        ("https", "app.example/path", "https://app.example", False),
        ("https", "user@app.example", "https://app.example", False),
    ],
)
def test_same_origin_needs_no_trusted_configuration(
    csrf_app, scheme, host, origin, accepted
):
    csrf_app.csrf_trusted_origins = []
    request = RequestFactory.create_request(
        environ={"HTTP_HOST": host, "wsgi.url_scheme": scheme},
        headers={"HTTP_ORIGIN": origin},
    )
    assert csrf_app.middleware[1].is_trusted_origin(request) is accepted


@pytest.mark.asyncio
async def test_other_allowed_hosts_are_not_trusted_sources(csrf_app, csrf_client):
    csrf_app.allowed_hosts = [re.compile(r"(?:app|other)\.example$")]
    assert await csrf_client(headers={"Origin": "http://other.example"}) == 403
    assert await csrf_client(headers={"Origin": "http://app.example"}) == 200


@pytest.mark.asyncio
async def test_invalid_destination_host_is_not_accepted(csrf_app, csrf_client):
    csrf_app.allowed_hosts = [re.compile(r"app\.example$")]
    assert (
        await csrf_client(
            host="attacker.invalid", headers={"Origin": "http://attacker.invalid"}
        )
        == 403
    )


@pytest.mark.asyncio
async def test_forwarded_headers_do_not_override_origin_comparison(csrf_client):
    assert (
        await csrf_client(
            headers={
                "Origin": "https://external.example",
                "X-Forwarded-Host": "external.example",
                "X-Forwarded-Proto": "https",
                "Forwarded": "host=external.example;proto=https",
            }
        )
        == 403
    )


@pytest.mark.asyncio
async def test_misspelled_referrer_does_not_satisfy_https_check(csrf_client):
    assert (
        await csrf_client(
            scheme="https", headers={"Referrer": "https://app.example/form"}
        )
        == 403
    )


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "", "Http-Origin": "https://trusted.example"},
        {"Referer": "", "Http-Referer": "https://app.example/form"},
        {"Http-Referer": "https://trusted.example/form"},
    ],
)
@pytest.mark.asyncio
async def test_prefixed_headers_cannot_replace_canonical_headers(csrf_client, headers):
    assert await csrf_client(scheme="https", headers=headers) == 403


@pytest.mark.asyncio
async def test_prefixed_origin_does_not_override_absent_origin(csrf_client):
    assert await csrf_client(headers={"Http-Origin": "null"}) == 200


@pytest.mark.parametrize(
    "headers",
    [{"X-Forwarded-Proto": "http"}, {"Forwarded": "proto=http"}],
)
@pytest.mark.asyncio
async def test_forwarded_headers_cannot_disable_https_referer_check(
    csrf_client, headers
):
    assert await csrf_client(scheme="https", headers=headers) == 403
