import httpx
import pytest

from spiderweb import HttpResponse, SpiderwebRouter
from spiderweb.exceptions import Forbidden, GeneralException
from spiderweb.middleware import SpiderwebMiddleware

pytestmark = pytest.mark.asyncio


async def fetch(app, **kwargs):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://testserver"
    ) as client:
        return await client.post("/", **kwargs)


@pytest.mark.parametrize(
    "length, body, status",
    [
        ("bad", b"", 400),
        ("-1", b"", 400),
        ("1", b"\xff", 400),
        ("4", b"abc", 400),
        ("20", b"", 413),
    ],
)
async def test_request_parse_failure(length, body, status):
    app = SpiderwebRouter(max_request_body_size=10)
    response = await fetch(app, headers={"Content-Length": length}, content=body)
    assert response.status_code == status
    assert response.content


@pytest.mark.parametrize("stage", ["route", "request", "view", "response", "post"])
@pytest.mark.parametrize("error, status", [(ValueError, 500), (Forbidden, 403)])
async def test_pipeline_failure(stage, error, status, monkeypatch):
    app = SpiderwebRouter()
    calls = []

    def fail(current):
        calls.append(current)
        if current == stage:
            raise error("failed")

    class Hooks(SpiderwebMiddleware):
        def process_request(self, request):
            fail("request")

        async def process_response(self, request, response):
            fail("response")
            response.headers["X-Frame-Options"] = "DENY"

        def post_process(self, request, response, rendered):
            fail("post")
            return rendered

    app.middleware = [Hooks(app)]

    @app.route("/")
    def view(request):
        fail("view")
        return HttpResponse("ok")

    if stage == "route":
        monkeypatch.setattr(app, "get_route", lambda path: fail("route"))
    response = await fetch(app)
    assert response.status_code == status
    assert response.content
    assert calls.count("response") == 1
    assert calls.count("post") <= 1
    if stage in {"route", "request", "view"}:
        assert response.headers["x-frame-options"] == "DENY"
        assert calls.count("post") == 1


async def test_header_encoding_failure():
    app = SpiderwebRouter()

    @app.route("/")
    def view(request):
        return HttpResponse("ok", headers={"X-Test": "\u2603"})

    response = await fetch(app)
    assert response.status_code == 500
    assert response.content


async def test_send_failure_does_not_restart_response():
    app = SpiderwebRouter()
    messages = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        messages.append(message["type"])
        if message["type"] == "http.response.body":
            raise OSError("disconnected")

    scope = {"type": "http", "method": "GET", "path": "/"}
    with pytest.raises(OSError, match="disconnected"):
        await app.asgi_app(scope, receive, send)
    assert messages == ["http.response.start", "http.response.body"]


async def test_control_flow_propagates():
    app = SpiderwebRouter()

    @app.route("/")
    def view(request):
        raise GeneralException("control flow")

    with pytest.raises(GeneralException):
        await fetch(app)
