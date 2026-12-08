import httpx
import pytest

from spiderweb import ConfigError
from spiderweb.response import HttpResponse
from spiderweb.tests.helpers import setup

pytestmark = [pytest.mark.xdist_group(name="shared_db"), pytest.mark.usefixtures("db")]

MW = "spiderweb.middleware.security_headers.SecurityHeadersMiddleware"


def _get_headers(app, environ, start_response, path="/"):
    @app.route(path)
    def index(request):
        return HttpResponse("ok")

    environ["PATH_INFO"] = path
    environ["REQUEST_METHOD"] = "GET"
    app(environ, start_response)
    return {k.lower(): v for k, v in start_response.headers}


def test_default_security_headers_applied():
    app, environ, start_response = setup(middleware=[MW])
    headers = _get_headers(app, environ, start_response)
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "content-security-policy" not in headers
    assert "strict-transport-security" not in headers


def test_custom_header_values():
    app, environ, start_response = setup(
        middleware=[MW],
        x_frame_options="SAMEORIGIN",
        referrer_policy="no-referrer",
        content_security_policy="default-src 'self'",
        strict_transport_security="max-age=31536000; includeSubDomains",
    )
    headers = _get_headers(app, environ, start_response)
    assert headers["x-frame-options"] == "SAMEORIGIN"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["content-security-policy"] == "default-src 'self'"
    assert headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"


def test_none_disables_header():
    app, environ, start_response = setup(middleware=[MW], x_frame_options=None)
    headers = _get_headers(app, environ, start_response)
    assert "x-frame-options" not in headers
    assert headers["x-content-type-options"] == "nosniff"


def test_view_set_header_not_overridden():
    app, environ, start_response = setup(middleware=[MW])

    @app.route("/")
    def index(request):
        return HttpResponse("ok", headers={"X-Frame-Options": "SAMEORIGIN"})

    environ["PATH_INFO"] = "/"
    environ["REQUEST_METHOD"] = "GET"
    app(environ, start_response)
    headers = {k.lower(): v for k, v in start_response.headers}
    assert headers["x-frame-options"] == "SAMEORIGIN"


def test_headers_applied_to_error_responses():
    app, environ, start_response = setup(middleware=[MW])
    environ["PATH_INFO"] = "/nonexistent"
    environ["REQUEST_METHOD"] = "GET"
    app(environ, start_response)
    assert start_response.status.startswith("404")
    headers = {k.lower(): v for k, v in start_response.headers}
    assert headers["x-content-type-options"] == "nosniff"


def test_invalid_x_frame_options_fails_startup():
    with pytest.raises(ConfigError):
        setup(middleware=[MW], x_frame_options="BOGUS")


def test_invalid_referrer_policy_fails_startup():
    with pytest.raises(ConfigError):
        setup(middleware=[MW], referrer_policy="sometimes")


@pytest.mark.asyncio
async def test_security_headers_in_asgi_mode():
    app, _, _ = setup(middleware=[MW])

    @app.route("/")
    def index(request):
        return HttpResponse("ok")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
