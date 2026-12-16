import json

import httpx
import pytest

from spiderweb.middleware import SpiderwebMiddleware
from spiderweb.middleware.sessions import Session
from spiderweb.response import JsonResponse
from spiderweb.tests.helpers import setup


@pytest.fixture(params=["wsgi", "asgi"])
def json_client(request):
    async def get(app, **kwargs):
        if request.param == "wsgi":
            with httpx.Client(
                transport=httpx.WSGITransport(app=app), base_url="http://testserver"
            ) as client:
                return client.get("/", **kwargs)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.asgi_app),
            base_url="http://testserver",
        ) as client:
            return await client.get("/", **kwargs)

    return get


@pytest.fixture(params=["json", "cached_json"])
def response_kind(request):
    return request.param


@pytest.fixture
def app_factory(tmp_path):
    apps = []

    def create(**kwargs):
        app, _, _ = setup(db=str(tmp_path / f"json-{len(apps)}.db"), **kwargs)
        apps.append(app)
        return app

    yield create
    for app in apps:
        app.db_engine.dispose()


@pytest.mark.parametrize("payload", [{}, {"message": "hello"}])
@pytest.mark.asyncio
async def test_json_response_hooks_run_once_in_reverse_order(
    app_factory, json_client, response_kind, payload
):
    app = app_factory()
    events = []
    calls = []

    class MarkerMiddleware(SpiderwebMiddleware):
        def process_response(self, request, response):
            assert isinstance(response, JsonResponse)
            events.append(("response", self.label))
            response.headers[f"x-{self.label}"] = str(len(calls))
            response.data["processed"] = True

        def post_process(self, request, response, rendered_response):
            assert json.loads(rendered_response) == {**payload, "processed": True}
            events.append(("post", self.label))
            return rendered_response

    first = MarkerMiddleware(app)
    first.label = "first"
    second = MarkerMiddleware(app)
    second.label = "second"
    app.middleware = [first, second]

    def view(request):
        calls.append(True)
        data = dict(payload)
        return JsonResponse(data=data)

    cached = response_kind.startswith("cached_")
    app.route("/")(app.cache(view) if cached else view)

    for number in range(1, 3):
        response = await json_client(app)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.json() == {**payload, "processed": True}
        assert response.headers["x-first"] == str(1 if cached else number)
        assert response.headers["x-second"] == str(1 if cached else number)
        assert (
            events
            == [
                ("response", "second"),
                ("response", "first"),
                ("post", "second"),
                ("post", "first"),
            ]
            * number
        )
    assert len(calls) == (1 if cached else 2)


@pytest.mark.parametrize(
    "source, status", [("view", 200), ("abort", 403), ("error", 500)]
)
@pytest.mark.asyncio
async def test_outbound_hooks_run_once_per_response(
    app_factory, json_client, source, status
):
    app = app_factory()
    events = []

    class Marker(SpiderwebMiddleware):
        def process_request(self, request):
            if source == "abort":
                return JsonResponse(data={}, status_code=403)

        def process_response(self, request, response):
            events.append(("response", response.status_code))

        def post_process(self, request, response, rendered_response):
            events.append(("post", response.status_code))
            return rendered_response

    app.middleware = [Marker(app)]

    @app.route("/")
    def view(request):
        if source == "abort":
            pytest.fail("A short-circuited request reached the view")
        if source == "error":
            raise RuntimeError("view failed")
        return JsonResponse(data={})

    response = await json_client(app)
    assert response.status_code == status
    assert events == [("response", status), ("post", status)]


@pytest.mark.asyncio
async def test_json_responses_persist_sessions_and_security_headers(
    app_factory, json_client, response_kind
):
    app = app_factory(
        middleware=[
            "spiderweb.middleware.cors.CorsMiddleware",
            "spiderweb.middleware.sessions.SessionMiddleware",
            "spiderweb.middleware.csrf.CSRFMiddleware",
            "spiderweb.middleware.security_headers.SecurityHeadersMiddleware",
        ],
        cors_allowed_origins=["http://client.example"],
    )
    calls = []

    def view(request):
        calls.append(True)
        request.SESSION["visits"] = request.SESSION.get("visits", 0) + 1
        data = {"visits": request.SESSION["visits"]}
        return JsonResponse(data=data)

    app.route("/")(app.cache(view) if response_kind.startswith("cached_") else view)
    cookie = None
    session_key = None
    for visits in range(1, 4):
        headers = {"Origin": "http://client.example"}
        if cookie is not None:
            headers["Cookie"] = cookie
        response = await json_client(app, headers=headers)
        assert response.status_code == 200
        assert response.json() == {"visits": visits}
        assert response.headers["content-type"] == "application/json"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert (
            response.headers["access-control-allow-origin"] == "http://client.example"
        )
        assert response.headers.get_list("vary") == ["origin"]
        cookies = response.headers.get_list("set-cookie")
        assert len(cookies) == 1
        assert "HttpOnly" in cookies[0]
        assert "SameSite=Lax" in cookies[0]
        cookie = cookies[0].split(";", 1)[0]
        current_key = response.cookies[app.session_cookie_name]
        if session_key is None:
            session_key = current_key
        assert current_key == session_key
        _, token_key = app.decrypt(response.headers["x-csrf-token"]).split("::")
        assert token_key == session_key
        with app.get_db_session() as session:
            stored = session.query(Session).one()
            assert stored.session_key == session_key
            assert json.loads(stored.session_data) == {"visits": visits}
    assert len(calls) == 3


@pytest.mark.parametrize("payload", [{}, {"message": "hello"}])
@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("with_middleware", [False, True])
@pytest.mark.asyncio
async def test_dictionary_responses_are_rejected(
    app_factory, json_client, payload, cached, with_middleware, caplog
):
    middleware = (
        ["spiderweb.middleware.security_headers.SecurityHeadersMiddleware"]
        if with_middleware
        else []
    )
    app = app_factory(middleware=middleware)
    calls = []

    def view(request):
        calls.append(True)
        return dict(payload)

    app.route("/")(app.cache(view) if cached else view)
    for _ in range(2):
        response = await json_client(app)
        assert response.status_code == 500
        assert response.json() == {"error": "Internal server error"}
        assert "Views must return an HttpResponse instance, got dict." in caplog.text
        if with_middleware:
            assert response.headers["x-content-type-options"] == "nosniff"
    assert len(calls) == 2
