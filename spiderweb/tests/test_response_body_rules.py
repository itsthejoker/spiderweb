import asyncio
from io import BytesIO
from wsgiref.handlers import SimpleHandler

import pytest

from spiderweb import SpiderwebRouter
from spiderweb.response import HttpResponse


def fetch_wsgi(app, method, content=b""):
    output = BytesIO()
    handler = SimpleHandler(
        BytesIO(content),
        output,
        BytesIO(),
        {
            "REQUEST_METHOD": method,
            "PATH_INFO": "/",
            "HTTP_HOST": "localhost",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "CONTENT_LENGTH": str(len(content)),
        },
    )
    handler.run(app)
    head, body = output.getvalue().split(b"\r\n\r\n", 1)
    status, *header_lines = head.split(b"\r\n")
    headers = dict(line.lower().split(b": ", 1) for line in header_lines)
    return int(status.split()[1]), headers, body


def fetch_asgi(app, method, content=b""):
    async def exchange():
        messages = []

        async def receive():
            return {"type": "http.request", "body": content}

        async def send(message):
            messages.append(message)

        scope = {
            "type": "http",
            "method": method,
            "path": "/",
            "headers": [(b"host", b"localhost")],
        }
        await app.asgi_app(scope, receive, send)
        start, body = messages
        assert start["type"] == "http.response.start"
        assert body["type"] == "http.response.body"
        assert not body.get("more_body", False)
        return start["status"], dict(start["headers"]), body["body"]

    return asyncio.run(exchange())


@pytest.fixture(params=[fetch_wsgi, fetch_asgi], ids=["wsgi", "asgi"])
def fetch(request):
    return request.param


@pytest.mark.parametrize(
    ("method", "status", "expected"),
    [
        ("GET", 200, b"payload"),
        ("HEAD", 200, b""),
        ("GET", 103, b""),
        ("GET", 204, b""),
        ("GET", 304, b""),
    ],
)
def test_body_rules_on_protocol_output(fetch, method, status, expected):
    app = SpiderwebRouter()

    @app.route("/", allowed_methods=["GET", "HEAD"])
    def view(request):
        return HttpResponse(
            "payload",
            status_code=status,
            headers={"Content-Length": "7", "ETag": '"tag"'},
        )

    actual_status, headers, body = fetch(app, method)
    assert actual_status == status
    assert body == expected
    assert headers[b"etag"] == b'"tag"'
    if status in (103, 204):
        assert b"content-length" not in headers or (
            fetch is fetch_wsgi and headers[b"content-length"] == b"0"
        )
    else:
        assert headers[b"content-length"] == b"7"


def test_cached_head_keeps_representation_headers_without_body(fetch):
    app = SpiderwebRouter()
    calls = []

    @app.route("/", allowed_methods=["GET", "HEAD"])
    @app.cache
    def view(request):
        calls.append(request.method)
        return HttpResponse("payload", headers={"Content-Length": "7"})

    for _ in range(2):
        status, headers, body = fetch(app, "HEAD")
        assert status == 200
        assert headers[b"content-length"] == b"7"
        assert body == b""
    assert calls == ["HEAD"]
    assert fetch(app, "GET")[2] == b"payload"


def test_head_rejection_has_no_body_and_does_not_enable_head(fetch):
    app = SpiderwebRouter()

    @app.route("/", allowed_methods=["GET"])
    def view(request):
        pytest.fail("HEAD must not run this view")

    status, _, body = fetch(app, "HEAD")
    assert status == 405
    assert body == b""


def test_head_body_limit_rejection_has_no_body(fetch):
    status, _, body = fetch(SpiderwebRouter(max_request_body_size=0), "HEAD", b"x")
    assert status == 413
    assert body == b""
