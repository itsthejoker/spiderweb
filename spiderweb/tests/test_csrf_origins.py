import re
from io import BytesIO
from wsgiref.util import setup_testing_defaults

import httpx
import pytest

from spiderweb import HttpResponse, SpiderwebRouter, StartupErrors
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


@pytest.mark.parametrize(
    ("origin", "trusted"),
    [
        ("https://trusted.example", True),
        ("https://trusted.example:443", True),
        ("https://one.partners.example", True),
        ("https://one.two.partners.example", True),
        ("https://trusted.example.attacker.invalid", False),
        ("https://trusted.example:443.attacker.invalid", False),
        ("https://trusted.example@attacker.invalid", False),
        ("http://trusted.example", False),
        ("https://trusted.example:444", False),
        ("https://partners.example", False),
        ("https://one.partners.example.attacker.invalid", False),
        ("null", False),
        (None, False),
    ],
)
@pytest.mark.parametrize("token", [None, "invalid-token"])
@pytest.mark.parametrize("protocol", ["wsgi", "asgi"])
@pytest.mark.asyncio
async def test_post_origin_exemption(csrf_app, origin, trusted, token, protocol):
    calls = []

    @csrf_app.route("/", allowed_methods=["POST"])
    def protected_view(request):
        calls.append(request)
        return HttpResponse("accepted")

    headers = {}
    if origin is not None:
        headers["Origin"] = origin
    if token is not None:
        headers["X-CSRF-Token"] = token

    if protocol == "wsgi":
        environ = {}
        setup_testing_defaults(environ)
        environ["REQUEST_METHOD"] = "POST"
        environ["HTTP_USER_AGENT"] = "test-client"
        environ["REMOTE_ADDR"] = "127.0.0.1"
        environ["wsgi.input"] = BytesIO()
        environ.update(
            {
                f"HTTP_{name.upper().replace('-', '_')}": value
                for name, value in headers.items()
            }
        )
        start_response = StartResponse()
        body = b"".join(csrf_app(environ, start_response))
        assert start_response.status.startswith("200" if trusted else "403")
        assert (body == b"accepted") is trusted
    else:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=csrf_app.asgi_app),
            base_url="http://testserver",
        ) as client:
            if trusted:
                response = await client.post("/", headers=headers)
                assert response.status_code == 200
                assert response.text == "accepted"
            else:
                with pytest.raises(CSRFError):
                    await client.post("/", headers=headers)

    assert len(calls) == int(trusted)


@pytest.mark.parametrize("protocol", ["wsgi", "asgi"])
@pytest.mark.asyncio
async def test_untrusted_or_missing_origin_still_accepts_valid_session_token(
    csrf_app, protocol
):
    @csrf_app.route("/", allowed_methods=["GET", "POST"])
    def protected_view(request):
        return HttpResponse("accepted")

    if protocol == "wsgi":
        environ = {}
        setup_testing_defaults(environ)
        environ["HTTP_USER_AGENT"] = "test-client"
        environ["REMOTE_ADDR"] = "127.0.0.1"
        start_response = StartResponse()
        csrf_app(environ, start_response)
        headers = start_response.get_headers()
        environ["HTTP_COOKIE"] = headers["set-cookie"].split(";", 1)[0]
        environ["HTTP_X_CSRF_TOKEN"] = headers["x-csrf-token"]
        environ["REQUEST_METHOD"] = "POST"
        for origin in [None, "https://trusted.example.attacker.invalid", "null"]:
            if origin is not None:
                environ["HTTP_ORIGIN"] = origin
            environ["wsgi.input"] = BytesIO()
            assert b"".join(csrf_app(environ, start_response)) == b"accepted"
            assert start_response.status.startswith("200")
    else:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=csrf_app.asgi_app),
            base_url="http://testserver",
        ) as client:
            response = await client.get("/")
            token = response.headers["x-csrf-token"]
            for origin in [None, "https://trusted.example.attacker.invalid", "null"]:
                headers = {"X-CSRF-Token": token}
                if origin is not None:
                    headers["Origin"] = origin
                response = await client.post("/", headers=headers)
                assert response.status_code == 200
                assert response.text == "accepted"
