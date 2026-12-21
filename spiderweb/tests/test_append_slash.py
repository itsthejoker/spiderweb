import httpx
import pytest

from spiderweb import SpiderwebRouter
from spiderweb.response import HttpResponse


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["wsgi", "asgi"])
@pytest.mark.parametrize(
    ("pattern", "path", "expected_body"),
    [
        ("/items/<int:value>", "/items/0042", "42"),
        (
            "/files/<path:value>",
            "/files/archive/report%3Ffinal%23v2",
            "archive/report?final#v2",
        ),
        ("/<path:value>", "/%2Fexample.test/item", "/example.test/item"),
    ],
)
async def test_parameterized_append_slash_redirect(
    protocol, pattern, path, expected_body
):
    app = SpiderwebRouter(append_slash=True)
    calls = []

    @app.route(pattern, allowed_methods=["GET"])
    def view(request, value):
        calls.append(value)
        return HttpResponse(str(value))

    async def send(method, target):
        if protocol == "wsgi":
            with httpx.Client(
                transport=httpx.WSGITransport(app=app), base_url="http://localhost"
            ) as client:
                return client.request(method, target)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://localhost"
        ) as client:
            return await client.request(method, target)

    rejected = await send("POST", path)
    assert rejected.status_code == 405
    assert rejected.headers["allow"] == "GET"

    redirect = await send("GET", path)
    assert redirect.status_code == 302
    assert redirect.headers["location"] == path + "/"
    assert calls == []

    target = await send("GET", redirect.headers["location"])
    assert target.status_code == 200
    assert target.text == expected_body
    assert len(calls) == 1
