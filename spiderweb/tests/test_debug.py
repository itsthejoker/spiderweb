import httpx
import pytest

from spiderweb.tests.helpers import setup

pytestmark = [pytest.mark.xdist_group(name="shared_db"), pytest.mark.usefixtures("db")]


def test_debug_true_returns_traceback_page():
    app, environ, start_response = setup(debug=True)

    @app.route("/boom")
    def boom(request):
        raise ValueError("something broke")

    environ["PATH_INFO"] = "/boom"
    environ["REQUEST_METHOD"] = "GET"
    body = b"".join(app(environ, start_response)).decode()

    assert start_response.status.startswith("500")
    assert "text/html" in start_response.get_headers()["content-type"]
    assert "ValueError" in body
    assert "something broke" in body
    assert "Traceback" in body
    assert "/boom" in body


def test_debug_false_returns_plain_500_without_traceback():
    app, environ, start_response = setup(debug=False)

    @app.route("/boom")
    def boom(request):
        raise ValueError("something broke")

    environ["PATH_INFO"] = "/boom"
    environ["REQUEST_METHOD"] = "GET"
    body = b"".join(app(environ, start_response)).decode()

    assert start_response.status.startswith("500")
    assert "something broke" not in body
    assert "Traceback" not in body
    assert "Internal server error" in body


def test_debug_page_escapes_html_in_exception():
    app, environ, start_response = setup(debug=True)

    @app.route("/boom")
    def boom(request):
        raise ValueError("<script>alert(1)</script>")

    environ["PATH_INFO"] = "/boom"
    environ["REQUEST_METHOD"] = "GET"
    body = b"".join(app(environ, start_response)).decode()

    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;" in body


def test_network_exceptions_still_use_error_routes_in_debug():
    """Unmatched routes still use the error routes in debug mode; only raised
    exceptions get the traceback page."""
    app, environ, start_response = setup(debug=True)

    environ["PATH_INFO"] = "/nonexistent"
    environ["REQUEST_METHOD"] = "GET"
    body = b"".join(app(environ, start_response)).decode()

    assert start_response.status.startswith("404")
    assert "Traceback" not in body
    assert "not found" in body


def test_raised_server_error_shows_debug_page_in_debug_mode():
    from spiderweb.exceptions import ServerError

    app, environ, start_response = setup(debug=True)

    @app.route("/error")
    def error(request):
        raise ServerError

    environ["PATH_INFO"] = "/error"
    environ["REQUEST_METHOD"] = "GET"
    body = b"".join(app(environ, start_response)).decode()

    assert start_response.status.startswith("500")
    assert "ServerError" in body
    assert "Traceback" in body


def test_raised_server_error_plain_response_when_not_debug():
    from spiderweb.exceptions import ServerError

    app, environ, start_response = setup(debug=False)

    @app.route("/error")
    def error(request):
        raise ServerError

    environ["PATH_INFO"] = "/error"
    environ["REQUEST_METHOD"] = "GET"
    body = b"".join(app(environ, start_response)).decode()

    assert start_response.status.startswith("500")
    assert "Traceback" not in body
    assert "Something went wrong" in body


@pytest.mark.asyncio
async def test_asgi_debug_true_returns_traceback_page():
    app, _, _ = setup(debug=True)

    @app.route("/boom")
    def boom(request):
        raise RuntimeError("asgi broke")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/boom")

    assert resp.status_code == 500
    assert "RuntimeError" in resp.text
    assert "asgi broke" in resp.text
    assert "Traceback" in resp.text


@pytest.mark.asyncio
async def test_asgi_raised_server_error_shows_debug_page_in_debug_mode():
    from spiderweb.exceptions import ServerError

    app, _, _ = setup(debug=True)

    @app.route("/error")
    def error(request):
        raise ServerError

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/error")

    assert resp.status_code == 500
    assert "ServerError" in resp.text
    assert "Traceback" in resp.text


@pytest.mark.asyncio
async def test_asgi_debug_false_returns_plain_500():
    app, _, _ = setup(debug=False)

    @app.route("/boom")
    def boom(request):
        raise RuntimeError("asgi broke")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/boom")

    assert resp.status_code == 500
    assert "asgi broke" not in resp.text
    assert "Traceback" not in resp.text
