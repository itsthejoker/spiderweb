import asyncio

import httpx
import pytest

from spiderweb.authentication import authenticate, login
from spiderweb.middleware.sessions import SessionMiddleware
from spiderweb.models import AnonymousUser, User
from spiderweb.request import Request
from spiderweb.response import HttpResponse
from spiderweb.tests.helpers import setup


def test_inactive_user_cannot_log_in(tmp_path):
    app, environ, _ = setup(db=str(tmp_path / "auth.db"))
    request = Request(environ=environ, server=app)
    request.user = AnonymousUser()
    with app.get_db_session() as db:
        user = User(username="disabled", is_active=False)
        user.set_password("password")
        db.add(user)
        db.commit()
        assert authenticate(request, user.username, "password") is None
        login(request, user)
        assert request.user.is_anonymous
        assert "_auth_user_id" not in request.SESSION


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["wsgi", "asgi"])
async def test_disabling_user_revokes_session(tmp_path, protocol):
    app, _, _ = setup(db=str(tmp_path / "sessions.db"))
    app.middleware = [SessionMiddleware(app)]

    @app.route("/login")
    def login_view(request):
        login(request, authenticate(request, "member", "password"))
        request.SESSION["private"] = True
        return HttpResponse("logged in")

    @app.route("/check")
    def check(request):
        if request.user.is_authenticated:
            return HttpResponse(request.user.username)
        return HttpResponse("anonymous" if not request.SESSION else "stale data")

    async def get(path, cookie=None):
        headers = {"Cookie": cookie} if cookie else {}
        if protocol == "asgi":
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.asgi_app),
                base_url="http://testserver",
            ) as client:
                return await client.get(path, headers=headers)
        with httpx.Client(
            transport=httpx.WSGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await asyncio.to_thread(client.get, path, headers=headers)

    with app.get_db_session() as db:
        user = User(username="member")
        user.set_password("password")
        db.add(user)
        db.commit()
        response = await get("/login")
        cookie = response.headers["set-cookie"].split(";")[0]
        assert (await get("/check", cookie)).text == "member"

        user.is_active = False
        db.commit()
        response = await get("/check", cookie)
        assert response.text == "anonymous"
        assert response.headers["set-cookie"].split(";")[0] != cookie

        user.is_active = True
        db.commit()
        assert (await get("/check", cookie)).text == "anonymous"
