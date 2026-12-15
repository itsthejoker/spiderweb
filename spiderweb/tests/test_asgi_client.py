import httpx
import pytest

from spiderweb import HttpResponse, SpiderwebRouter
from spiderweb.asgi import build_environ_from_asgi
from spiderweb.middleware.sessions import Session
from spiderweb.utils import get_client_address


@pytest.mark.parametrize("client", [None, (), ("", 0)])
def test_missing_client_does_not_trust_forwarded_address(client):
    scope = {
        "method": "GET",
        "path": "/",
        "client": client,
        "headers": [(b"x-forwarded-for", b"192.0.2.1")],
    }
    environ = build_environ_from_asgi(scope, b"")
    assert get_client_address(environ) == "unknown"


@pytest.mark.asyncio
async def test_cache_separates_peers_with_identical_headers():
    app = SpiderwebRouter()
    calls = []

    @app.route("/")
    @app.cache
    def index(request):
        calls.append(request.META["REMOTE_ADDR"])
        return HttpResponse(request.META["client_address"])

    for address, port in [
        ("192.0.2.1", 1234),
        ("192.0.2.1", 5678),
        ("2001:db8::2", 1234),
    ]:
        transport = httpx.ASGITransport(app=app.asgi_app, client=(address, port))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/", headers={"X-Forwarded-For": "192.0.2.99"})
        assert response.text == address
    assert calls == ["192.0.2.1", "2001:db8::2"]


@pytest.mark.asyncio
async def test_session_records_server_supplied_address(tmp_path):
    app = SpiderwebRouter(
        db=str(tmp_path / "sessions.db"),
        middleware=["spiderweb.middleware.sessions.SessionMiddleware"],
    )
    app.create_tables()

    @app.route("/")
    def index(request):
        return HttpResponse(request.environ["REMOTE_PORT"])

    transport = httpx.ASGITransport(app=app.asgi_app, client=("192.0.2.1", 1234))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        response = await client.get("/", headers={"X-Forwarded-For": "192.0.2.99"})
    assert response.text == "1234"
    with app.get_db_session() as db:
        assert db.query(Session).one().ip_address == "192.0.2.1"
