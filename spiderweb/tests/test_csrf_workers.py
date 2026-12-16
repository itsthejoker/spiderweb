import httpx
import pytest
from cryptography.fernet import Fernet

from spiderweb import HttpResponse, SpiderwebRouter
from spiderweb.exceptions import ConfigError


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.delenv("SPIDERWEB_SECRET_KEY", raising=False)
    routers = []

    def create(**options):
        app = SpiderwebRouter(
            base_dir=tmp_path,
            middleware=[
                "spiderweb.middleware.sessions.SessionMiddleware",
                "spiderweb.middleware.csrf.CSRFMiddleware",
            ],
            **options,
        )
        routers.append(app)

        @app.route("/")
        def index(request):
            return HttpResponse("accepted")

        return app

    yield create
    for app in routers:
        app.db_engine.dispose()


def test_ephemeral_csrf_key_warns_at_startup(worker, caplog):
    app = worker()
    assert "SPIDERWEB_SECRET_KEY" in caplog.text
    assert app.secret_key.decode() not in caplog.text


@pytest.mark.parametrize("key", ["", "invalid-key", b"", b"invalid-key"])
def test_invalid_explicit_key_fails_without_disclosing_value(worker, key):
    with pytest.raises(ConfigError, match="secret_key") as error:
        worker(secret_key=key)
    assert "invalid-key" not in str(error.value)


def test_empty_environment_key_is_not_an_ephemeral_fallback(worker, monkeypatch):
    monkeypatch.setenv("SPIDERWEB_SECRET_KEY", "")
    with pytest.raises(ConfigError, match="secret_key"):
        worker()


def test_explicit_key_takes_precedence(worker, monkeypatch):
    monkeypatch.setenv("SPIDERWEB_SECRET_KEY", Fernet.generate_key().decode())
    key = Fernet.generate_key()
    app = worker(secret_key=key)
    assert app.secret_key == key


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True], ids=["peer", "restart"])
@pytest.mark.parametrize("source", ["argument", "environment", "rotated", "ephemeral"])
async def test_csrf_across_workers(worker, monkeypatch, restart, source):
    key = Fernet.generate_key().decode()
    options = {}
    if source == "environment":
        monkeypatch.setenv("SPIDERWEB_SECRET_KEY", key)
    elif source != "ephemeral":
        options["secret_key"] = key

    issuer = worker(**options)
    issuer.create_tables()
    with httpx.Client(
        transport=httpx.WSGITransport(app=issuer), base_url="http://testserver"
    ) as client:
        issued = client.get("/")
    if restart:
        issuer.db_engine.dispose()
    if source == "rotated":
        options["secret_key"] = Fernet.generate_key()
    verifier = worker(**options)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=verifier.asgi_app),
        base_url="http://testserver",
        cookies=issued.cookies,
    ) as client:
        result = await client.post(
            "/", headers={"X-CSRF-Token": issued.headers["X-CSRF-Token"]}
        )
    assert result.status_code == (200 if source in {"argument", "environment"} else 403)
