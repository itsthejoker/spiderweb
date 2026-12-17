import asyncio
import warnings

import httpx
import pytest

from spiderweb import SpiderwebRouter
from spiderweb.response import HttpResponse
from spiderweb.routes import View


class AsyncView(View):
    async def get(self, request, number):
        await asyncio.sleep(0)
        return HttpResponse(f"class:{number + 1}")


class AsyncCallable:
    async def __call__(self, request, number):
        await asyncio.sleep(0)
        return HttpResponse(f"callable:{number + 1}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "expected"), [(AsyncView, "class:42"), (AsyncCallable(), "callable:42")]
)
async def test_async_view_dispatch_matches_wsgi(handler, expected):
    app = SpiderwebRouter()
    app.add_route("/value/<int:number>", handler)

    def fetch_wsgi():
        with httpx.Client(
            transport=httpx.WSGITransport(app=app), base_url="http://test"
        ) as client:
            return client.get("/value/41")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        wsgi = await asyncio.to_thread(fetch_wsgi)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://test"
        ) as client:
            asgi = await client.get("/value/41")

    assert not any("was never awaited" in str(warning.message) for warning in caught)
    assert wsgi.status_code == asgi.status_code == 200
    assert wsgi.text == asgi.text == expected


@pytest.mark.asyncio
async def test_sync_view_can_return_custom_awaitable():
    class ResponseAwaitable:
        def __await__(self):
            return self.resolve().__await__()

        async def resolve(self):
            return HttpResponse("resolved")

    app = SpiderwebRouter()

    @app.route("/")
    def handler(request):
        return ResponseAwaitable()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.asgi_app), base_url="http://test"
    ) as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert response.text == "resolved"
