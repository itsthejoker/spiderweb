import json
from urllib.parse import urlencode

import httpx
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from spiderweb import HttpResponse, SpiderwebRouter

pytestmark = pytest.mark.asyncio


async def stream(*chunks):
    for chunk in chunks:
        yield chunk


@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "application/json", "application/x-www-form-urlencoded"],
)
@given(expected=st.text(min_size=1, max_size=40), chunk_size=st.integers(1, 16))
@example(expected="café", chunk_size=4)
async def test_streamed_body_without_length(content_type, expected, chunk_size):
    if content_type == "application/json":
        payload = json.dumps({"name": expected}).encode()
    elif content_type == "application/x-www-form-urlencoded":
        payload = urlencode({"name": expected}).encode()
    else:
        payload = expected.encode()
    size = len(payload)
    chunks = [
        payload[start : start + chunk_size] for start in range(0, size, chunk_size)
    ]
    app = SpiderwebRouter(max_request_body_size=size)

    @app.route("/")
    def echo(request):
        if content_type == "application/json":
            value = request.json()["name"]
        elif request.is_form_request():
            value = request.POST["name"]
        else:
            value = request.content
        return HttpResponse(value, headers={"X-Size": request.META["CONTENT_LENGTH"]})

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/", content=stream(*chunks), headers={"Content-Type": content_type}
        )
    assert "content-length" not in response.request.headers
    assert response.status_code == 200
    assert response.headers["x-size"] == str(size)
    assert response.text == expected


@pytest.mark.parametrize(
    "lengths,limit,status",
    [([], 4, 413), (["0"], 5, 400), (["4"], 5, 400), (["4", "5"], 5, 400)],
)
async def test_streamed_body_rejected_before_dispatch(lengths, limit, status):
    app = SpiderwebRouter(max_request_body_size=limit)

    @app.route("/")
    def unexpected(request):
        pytest.fail("Invalid request reached the view")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/",
            content=stream(b"hel", b"lo"),
            headers=[("Content-Length", length) for length in lengths],
        )
    assert response.status_code == status


async def test_disconnect_does_not_dispatch_partial_body():
    app = SpiderwebRouter()
    messages = iter(
        [
            {"type": "http.request", "body": b"partial", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )

    @app.route("/")
    def unexpected(request):
        pytest.fail("Partial request reached the view")

    async def receive():
        return next(messages)

    async def send(message):
        pytest.fail("Sent a response after disconnect")

    scope = {"type": "http", "method": "POST", "path": "/"}
    await app.asgi_app(scope, receive, send)
