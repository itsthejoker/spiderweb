from datetime import datetime

import pytest

from spiderweb.authentication import login, logout
from spiderweb.middleware.sessions import SessionMiddleware
from spiderweb.models import User
from spiderweb.response import HttpResponse
from spiderweb.tests.helpers import setup


@pytest.mark.xdist_group(name="shared_db")
@pytest.mark.usefixtures("db")
def test_session_persistence_login_logout():
    app, environ, start_response = setup()
    app.middleware = [SessionMiddleware(app)]
    db = app.get_db_session()

    user = User(
        username="persistent",
        first_name="Test",
        last_name="User",
        email="test@example.com",
    )
    user.set_password("pass")
    db.add(user)
    db.commit()

    @app.route("/login")
    def login_view(request):
        login(request, user)
        return HttpResponse("logged in")

    @app.route("/check")
    def check_view(request):
        if request.user.is_authenticated:
            return HttpResponse(f"user: {request.user.username}")
        return HttpResponse("anonymous")

    @app.route("/logout")
    def logout_view(request):
        logout(request)
        return HttpResponse("logged out")

    # Request 1: login
    environ["PATH_INFO"] = "/login"
    environ["REQUEST_METHOD"] = "GET"
    environ["HTTP_USER_AGENT"] = "pytest"
    body_iter = app(environ, start_response)
    response_body = b"".join(body_iter)
    assert response_body == b"logged in"

    # Extract session cookie
    headers = start_response.headers
    print("HEADERS:", headers)
    set_cookie = next((v for k, v in headers if k.lower() == "set-cookie"), "")
    assert set_cookie
    session_cookie = set_cookie.split(";")[0]

    # Request 2: check persistence
    environ["PATH_INFO"] = "/check"
    environ["HTTP_COOKIE"] = session_cookie
    environ["HTTP_USER_AGENT"] = "pytest"
    start_response.status = ""
    start_response.headers = []
    body_iter = app(environ, start_response)
    response_body = b"".join(body_iter)
    assert response_body == b"user: persistent"

    # Request 3: logout
    environ["PATH_INFO"] = "/logout"
    environ["HTTP_COOKIE"] = session_cookie
    environ["HTTP_USER_AGENT"] = "pytest"
    start_response.status = ""
    start_response.headers = []
    body_iter = app(environ, start_response)
    response_body = b"".join(body_iter)
    assert response_body == b"logged out"

    # Extract new session cookie after logout
    headers = start_response.headers
    set_cookie_new = next((v for k, v in headers if k.lower() == "set-cookie"), "")
    assert set_cookie_new
    new_session_cookie = set_cookie_new.split(";")[0]

    # Request 4: check after logout with new cookie
    environ["PATH_INFO"] = "/check"
    environ["HTTP_COOKIE"] = new_session_cookie
    environ["HTTP_USER_AGENT"] = "pytest"
    start_response.status = ""
    start_response.headers = []
    body_iter = app(environ, start_response)
    response_body = b"".join(body_iter)
    assert response_body == b"anonymous"

    # Request 5: replaying the pre-logout cookie must NOT restore an
    # authenticated user -- logout() revokes the old session row server-side.
    environ["PATH_INFO"] = "/check"
    environ["HTTP_COOKIE"] = session_cookie
    start_response.status = ""
    start_response.headers = []
    body_iter = app(environ, start_response)
    response_body = b"".join(body_iter)
    assert response_body == b"anonymous"

    # The old authenticated session row is gone from the database.
    from spiderweb.middleware.sessions import Session

    old_key = session_cookie.split("=", 1)[1]
    remaining = db.query(Session).filter(Session.session_key == old_key).first()
    assert remaining is None

    db.close()


def test_logout_deletes_existing_session_row(tmp_path):
    """logout() removes the current session row from the database."""
    from spiderweb.middleware.sessions import Session, SessionMiddleware
    from spiderweb.request import Request

    # isolated db: the shared spiderweb-tests.db must not accumulate Session rows
    app, environ, _ = setup(db=str(tmp_path / "logout-row.db"))
    app.middleware = [SessionMiddleware(app)]
    db = app.get_db_session()

    session = Session(
        session_key="to-be-revoked",
        user_id="1",
        session_data='{"_auth_user_id": "1"}',
        created_at=datetime.now(),
        last_active=datetime.now(),
        ip_address="1.1.1.1",
        user_agent="pytest",
    )
    db.add(session)
    db.commit()

    req = Request(environ=environ, server=app)
    req.SESSION = {"_auth_user_id": "1"}
    req._session["id"] = "to-be-revoked"
    req._session["new_session"] = False

    logout(req)

    assert (
        db.query(Session).filter(Session.session_key == "to-be-revoked").first() is None
    )
    db.close()


@pytest.mark.xdist_group(name="shared_db")
@pytest.mark.usefixtures("db")
def test_login_invalidates_pre_login_session_cookie():
    """Session fixation: a cookie known before login must not authenticate after."""
    app, environ, start_response = setup()
    app.middleware = [SessionMiddleware(app)]
    db = app.get_db_session()

    user = User(username="fixation", email="fix@example.com")
    user.set_password("pass")
    db.add(user)
    db.commit()

    @app.route("/login")
    def login_view(request):
        login(request, user)
        return HttpResponse("logged in")

    @app.route("/check")
    def check_view(request):
        if request.user.is_authenticated:
            return HttpResponse(f"user: {request.user.username}")
        return HttpResponse("anonymous")

    def do_request(path, cookie=None):
        environ["PATH_INFO"] = path
        environ["REQUEST_METHOD"] = "GET"
        environ["HTTP_USER_AGENT"] = "pytest"
        if cookie:
            environ["HTTP_COOKIE"] = cookie
        else:
            environ.pop("HTTP_COOKIE", None)
        start_response.status = ""
        start_response.headers = []
        body = b"".join(app(environ, start_response))
        set_cookie = next(
            (v for k, v in start_response.headers if k.lower() == "set-cookie"), ""
        )
        return body, set_cookie.split(";")[0] if set_cookie else None

    # Request 1: anonymous visit establishes session cookie K1 (the "fixed" ID)
    _, fixed_cookie = do_request("/check")
    assert fixed_cookie

    # Request 2: login with the fixed cookie — must rotate to a new key
    _, login_cookie = do_request("/login", cookie=fixed_cookie)
    assert login_cookie
    assert login_cookie != fixed_cookie

    # Request 3: the new cookie authenticates
    body, _ = do_request("/check", cookie=login_cookie)
    assert body == b"user: fixation"

    # Request 4: the pre-login cookie must NOT authenticate (fixation blocked)
    body, _ = do_request("/check", cookie=fixed_cookie)
    assert body == b"anonymous"

    db.close()
