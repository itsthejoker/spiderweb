"""Extra coverage tests for spiderweb/main.py uncovered branches."""

import sys
import types
from unittest.mock import Mock
from wsgiref.util import setup_testing_defaults

import pytest

from spiderweb import SpiderwebRouter
from spiderweb.exceptions import ServerError
from spiderweb.middleware.base import SpiderwebMiddleware
from spiderweb.response import HttpResponse, TemplateResponse
from spiderweb.tests.helpers import setup

pytestmark = [pytest.mark.xdist_group(name="shared_db"), pytest.mark.usefixtures("db")]


def _get_environ(path="/"):
    environ = {}
    setup_testing_defaults(environ)
    environ["REQUEST_METHOD"] = "GET"
    environ["PATH_INFO"] = path
    return environ


# ---------------------------------------------------------------------------
# Database setup: no db arg → default path (line 176 branch)
# ---------------------------------------------------------------------------


def test_router_default_db_path(tmp_path):
    """SpiderwebRouter without db= uses spiderweb.db relative to BASE_DIR."""
    app = SpiderwebRouter(base_dir=tmp_path)
    db_path = tmp_path / "spiderweb.db"
    assert app.db_engine.url.database == str(db_path)
    assert not db_path.exists()
    app.db_engine.dispose()


def test_router_db_url_string(tmp_path):
    """db= as a connection URL string uses create_engine (line 172 branch)."""
    db_url = f"sqlite:///{tmp_path / 'url.db'}"
    app = SpiderwebRouter(base_dir=tmp_path, db=db_url)
    # The engine was created from a URL
    assert "sqlite" in str(app.db_engine.url)
    app.db_engine.dispose()


def test_router_db_engine_object(tmp_path):
    """db= as an already-constructed Engine is used directly (line 168 branch)."""
    from sqlalchemy import create_engine as _create_engine

    engine = _create_engine(f"sqlite:///{tmp_path / 'engine.db'}", future=True)
    app = SpiderwebRouter(base_dir=tmp_path, db=engine)
    assert app.db_engine is engine
    app.db_engine.dispose()


def test_router_media_dir_created_when_missing(tmp_path):
    """media_dir that doesn't exist is created automatically."""
    media_path = tmp_path / "uploads"
    assert not media_path.exists()
    app = SpiderwebRouter(
        base_dir=tmp_path,
        db=str(tmp_path / "sw.db"),
        media_dir=str(media_path),
    )
    assert media_path.exists()
    app.db_engine.dispose()


def test_router_media_dir_debug_adds_route(tmp_path):
    """media_dir + debug=True registers a route for serving media files."""
    from spiderweb.exceptions import NotFound

    media_path = tmp_path / "media"
    media_path.mkdir()
    app = SpiderwebRouter(
        base_dir=tmp_path,
        db=str(tmp_path / "sw.db"),
        media_dir=str(media_path),
        debug=True,
    )
    try:
        handler, _, _ = app.get_route("/media/somefile.jpg")
        assert handler is not None
    except NotFound:
        pytest.fail("Media route was not registered in debug mode")
    finally:
        app.db_engine.dispose()


# ---------------------------------------------------------------------------
# staticfiles_dirs + debug=True adds static file route (lines 230-239)
# ---------------------------------------------------------------------------


def test_debug_staticfiles_adds_route(tmp_path):
    """When debug=True and staticfiles_dirs is set, a static route is added."""
    static_dir = tmp_path / "static"
    static_dir.mkdir()

    app = SpiderwebRouter(
        base_dir=tmp_path.parent,
        db=str(tmp_path / "sw.db"),
        debug=True,
        staticfiles_dirs=[str(static_dir)],
    )
    # A route matching /static/<path> should have been registered
    from spiderweb.exceptions import NotFound

    try:
        handler, _, _ = app.get_route("/static/somefile.txt")
        assert handler is not None
    except NotFound:
        pytest.fail("Static route was not registered in debug mode")
    finally:
        app.db_engine.dispose()


def test_missing_template_starts_one_generic_wsgi_error(caplog):
    app = SpiderwebRouter()

    @app.route("/")
    def index(request):
        return TemplateResponse(request, "private-missing-template.html")

    start_response = Mock()
    body = b"".join(app(_get_environ(), start_response))
    start_response.assert_called_once_with(
        "500 Internal Server Error", [("Content-Type", "text/plain; charset=utf-8")]
    )
    assert body == b"Internal Server Error"
    assert "private-missing-template.html" in caplog.text


def test_post_process_failure_discards_original_wsgi_response(caplog):
    app = SpiderwebRouter()

    class BrokenMiddleware(SpiderwebMiddleware):
        def post_process(self, request, response, rendered_response):
            raise RuntimeError("private middleware detail")

    app.middleware.append(BrokenMiddleware(app))

    @app.route("/")
    def index(request):
        return HttpResponse("private body", headers={"X-Private": "private header"})

    start_response = Mock()
    body = b"".join(app(_get_environ(), start_response))
    start_response.assert_called_once_with(
        "500 Internal Server Error", [("Content-Type", "text/plain; charset=utf-8")]
    )
    assert body == b"Internal Server Error"
    assert "private middleware detail" in caplog.text


def test_invalid_rendered_chunk_starts_generic_wsgi_error():
    app = SpiderwebRouter()

    class BrokenResponse(HttpResponse):
        def render(self):
            return [b"partial body", None]

    @app.route("/")
    def index(request):
        return BrokenResponse("unused")

    start_response = Mock()
    result = app(_get_environ(), start_response)
    start_response.assert_called_once_with(
        "500 Internal Server Error", [("Content-Type", "text/plain; charset=utf-8")]
    )
    assert b"".join(result) == b"Internal Server Error"


def test_wsgi_start_failure_does_not_retry_render_error():
    app = SpiderwebRouter()

    @app.route("/")
    def index(request):
        return TemplateResponse(request, "missing.html")

    start_response = Mock(side_effect=RuntimeError("transport failed"))
    with pytest.raises(RuntimeError, match="transport failed"):
        app(_get_environ(), start_response)
    start_response.assert_called_once()


# ---------------------------------------------------------------------------
# check_valid_host: missing host header → 403 (line 364)
# ---------------------------------------------------------------------------


def test_check_valid_host_no_host_header():
    """Request with no HTTP_HOST header results in 403."""
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return HttpResponse("ok")  # pragma: no cover

    # Remove the HTTP_HOST header that setup_testing_defaults would add
    environ.pop("HTTP_HOST", None)

    app(environ, start_response)
    assert start_response.status.startswith("403")


# ---------------------------------------------------------------------------
# check_valid_host: host not in allowed list → 403 (line 368)
# ---------------------------------------------------------------------------


def test_check_valid_host_rejected_host():
    """A host not matching allowed_hosts gets a 403."""
    app, environ, start_response = setup(allowed_hosts=["onlythishost.com"])

    @app.route("/")
    def index(request):
        return HttpResponse("ok")  # pragma: no cover

    environ["HTTP_HOST"] = "evil.example.com"
    app(environ, start_response)
    assert start_response.status.startswith("403")


# ---------------------------------------------------------------------------
# __call__: middleware abort path (line 382+)
# ---------------------------------------------------------------------------


def test_wsgi_middleware_aborts_request():
    """Middleware returning a response from process_request short-circuits the handler."""
    mod_name = "_spiderweb_wsgi_abort_tmp"
    mod = types.ModuleType(mod_name)

    class _AbortMiddleware(SpiderwebMiddleware):
        def process_request(self, request):
            return HttpResponse("blocked", status_code=403)

    mod._AbortMiddleware = _AbortMiddleware
    sys.modules[mod_name] = mod
    try:
        app, environ, start_response = setup(
            middleware=[f"{mod_name}._AbortMiddleware"]
        )

        @app.route("/")
        def index(request):
            return HttpResponse("ok")  # pragma: no cover

        result = app(environ, start_response)
        assert start_response.status.startswith("403")
        assert b"blocked" in b"".join(result)
    finally:
        sys.modules.pop(mod_name, None)


# ---------------------------------------------------------------------------
# __call__: view returns None → NoResponseError propagates
# ---------------------------------------------------------------------------


def test_wsgi_view_returns_none_raises():
    """A view returning None causes NoResponseError to propagate (not caught by WSGI)."""
    from spiderweb.exceptions import NoResponseError

    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return None

    with pytest.raises(NoResponseError):
        app(environ, start_response)


# ---------------------------------------------------------------------------
# prepare_and_fire_response: TemplateResponse sets loaders (lines 334-336)
# ---------------------------------------------------------------------------


def test_prepare_and_fire_template_response():
    """TemplateResponse returned from a handler is rendered correctly."""
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return TemplateResponse(
            request,
            template_string="Hello {{ name }}",
            context={"name": "Spiderweb"},
        )

    result = app(environ, start_response)
    assert b"Hello Spiderweb" in b"".join(result)


# ---------------------------------------------------------------------------
# prepare_and_fire_response: exception in process_response_middleware → 500 fallback
# ---------------------------------------------------------------------------


def test_prepare_and_fire_response_exception_returns_500():
    """An exception in process_response_middleware is caught and returns 500."""
    mod_name = "_spiderweb_pafr_boom_tmp"
    mod = types.ModuleType(mod_name)

    class _BoomResponseMiddleware(SpiderwebMiddleware):
        def process_response(self, request, response):
            raise RuntimeError("response middleware exploded")

    mod._BoomResponseMiddleware = _BoomResponseMiddleware
    sys.modules[mod_name] = mod
    try:
        app, environ, start_response = setup(
            middleware=[f"{mod_name}._BoomResponseMiddleware"]
        )

        @app.route("/")
        def index(request):
            return HttpResponse("ok")

        app(environ, start_response)
        assert start_response.status.startswith("500")
    finally:
        sys.modules.pop(mod_name, None)


# ---------------------------------------------------------------------------
# send_error_response: basic path
# ---------------------------------------------------------------------------


def test_send_error_response_basic():
    """send_error_response writes error details to the response body."""
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        raise ServerError("something broke")

    result = app(environ, start_response)
    body = b"".join(result)
    assert b"Something went wrong" in body


def test_library_does_not_configure_root_logger():
    import logging

    from spiderweb.main import console_logger

    # the library logger has its own handler and level, so output still works
    assert console_logger is not logging.getLogger()
    assert console_logger.handlers
    assert console_logger.level == logging.INFO
    # the root logger is left at the stdlib default (basicConfig would set INFO)
    assert logging.getLogger().level == logging.WARNING
