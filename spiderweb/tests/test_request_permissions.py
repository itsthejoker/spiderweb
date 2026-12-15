import asyncio

import httpx
import pytest
from sqlalchemy.orm import object_session

from spiderweb.authentication import authenticate, login
from spiderweb.models import Permission, User
from spiderweb.response import HttpResponse
from spiderweb.tests.helpers import setup


@pytest.fixture
def app(tmp_path):
    router, _, _ = setup(
        db=str(tmp_path / "permissions.db"),
        middleware=["spiderweb.middleware.sessions.SessionMiddleware"],
    )
    with router.get_db_session() as db:
        user = User(username="editor")
        user.set_password("password")
        user.permissions.append(Permission(name="Publish", codename="publish_post"))
        db.add(user)
        db.commit()
    yield router
    router.db_engine.dispose()


def test_authenticate_returns_readable_permissions(app):
    request = app.get_request({"REQUEST_METHOD": "GET", "PATH_INFO": "/"})
    user = authenticate(request, "editor", "password")
    assert object_session(user) is None
    assert [permission.codename for permission in user.permissions] == ["publish_post"]


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["wsgi", "asgi"])
async def test_session_permissions_refresh_each_request(app, protocol):
    @app.route("/login", allowed_methods=["POST"])
    def sign_in(request):
        login(request, authenticate(request, "editor", "password"))
        return HttpResponse("logged in")

    @app.route("/publish", allowed_methods=["POST"])
    def publish(request):
        if not request.user.is_authenticated:
            return HttpResponse("Anonymous", status_code=401)
        if not any(
            perm.codename == "publish_post" for perm in request.user.permissions
        ):
            return HttpResponse("Forbidden", status_code=403)
        return HttpResponse("Published")

    async def post(path, cookie=None):
        headers = {"Cookie": cookie} if cookie else {}
        if protocol == "asgi":
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.asgi_app),
                base_url="http://testserver",
            ) as client:
                return await client.post(path, headers=headers)
        with httpx.Client(
            transport=httpx.WSGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await asyncio.to_thread(client.post, path, headers=headers)

    response = await post("/login")
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].split(";")[0]
    assert (await post("/publish", cookie)).status_code == 200
    with app.get_db_session() as db:
        user = db.query(User).one()
        user.permissions.clear()
        db.commit()
    assert (await post("/publish", cookie)).status_code == 403
