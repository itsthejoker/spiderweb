import pytest
from hypothesis import given
from hypothesis import strategies as st
from jinja2 import TemplateNotFound
from markupsafe import Markup, escape

from spiderweb import ConfigError
from spiderweb.constants import DEFAULT_ENCODING
from spiderweb.exceptions import (
    GeneralException,
    NoResponseError,
    ReverseNotFound,
    SpiderwebException,
    SpiderwebNetworkException,
)
from spiderweb.response import (
    FileResponse,
    HttpResponse,
    JsonResponse,
    RedirectResponse,
    TemplateResponse,
)
from spiderweb.tests.helpers import setup


@given(st.text())
def test_http_response(text):
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return HttpResponse(text)

    assert app(environ, start_response) == [bytes(text, DEFAULT_ENCODING)]


def test_json_response():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return JsonResponse(data={"message": "text"})

    assert app(environ, start_response) == [
        bytes('{"message": "text"}', DEFAULT_ENCODING)
    ]


def test_dict_response():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return {"message": "Hello, World!"}

    assert app(environ, start_response) == [b'{"message": "Hello, World!"}']


@given(st.text())
def test_template_response(text):
    app, environ, start_response = setup()
    template = "MESSAGE: {{ message }}"

    @app.route("/")
    def index(request):
        return TemplateResponse(
            request, template_string=template, context={"message": text}
        )

    assert app(environ, start_response) == [
        b"MESSAGE: " + bytes(str(escape(text)), DEFAULT_ENCODING)
    ]


def test_redirect_response():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return RedirectResponse(location="/redirected")

    assert app(environ, start_response) == [b"None"]
    assert start_response.get_headers()["location"] == "/redirected"


def test_add_route_at_server_start():
    def index(request):
        return RedirectResponse(location="/redirected")

    def view2(request):
        return HttpResponse("View 2")

    app, environ, start_response = setup(
        routes=[
            ("/", index, {"allowed_methods": ["GET", "POST"], "csrf_exempt": True}),
            ("/view2", view2),
        ]
    )

    assert app(environ, start_response) == [b"None"]
    assert start_response.get_headers()["location"] == "/redirected"


def test_redirect_on_append_slash():
    app, environ, start_response = setup(append_slash=True)

    @app.route("/hello")
    def index(request):
        pass

    environ["PATH_INFO"] = "/hello"
    assert app(environ, start_response) == [b"None"]
    assert start_response.get_headers()["location"] == "/hello/"


@given(st.text())
def test_template_response_with_template(text):
    app, environ, start_response = setup(templates_dirs=["spiderweb/tests"])

    @app.route("/")
    def index(request):
        return TemplateResponse(request, "test.html", context={"message": text})

    assert app(environ, start_response) == [
        b"TEMPLATE! " + bytes(str(escape(text)), DEFAULT_ENCODING)
    ]


def test_string_template_autoescapes_untrusted_context():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return TemplateResponse(
            request,
            template_string="{{ value }}",
            context={"value": "<b>user text</b>"},
        )

    assert app(environ, start_response) == [b"&lt;b&gt;user text&lt;/b&gt;"]


def test_file_template_autoescapes_untrusted_context():
    app, environ, start_response = setup(templates_dirs=["spiderweb/tests"])

    @app.route("/")
    def index(request):
        return TemplateResponse(
            request, "test.html", context={"message": "<b>user text</b>"}
        )

    assert app(environ, start_response) == [b"TEMPLATE! &lt;b&gt;user text&lt;/b&gt;"]


def test_trusted_markup_still_renders_intentionally():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return TemplateResponse(
            request,
            template_string="{{ value }}",
            context={"value": Markup("<b>trusted</b>")},
        )

    assert app(environ, start_response) == [b"<b>trusted</b>"]


def test_internal_template_resolves_without_templates_dirs():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return TemplateResponse(
            request,
            "_internal/debug.html",
            context={
                "title": "T",
                "traceback": "tb",
                "status_code": 500,
                "error_type": "ValueError",
                "error_message": "broke",
            },
        )

    body = b"".join(app(environ, start_response)).decode()
    assert "ValueError" in body
    # the internal base.html includes the pico CSS partial
    assert "Pico CSS" in body


def test_user_template_overrides_internal_by_path(tmp_path):
    internal_dir = tmp_path / "_internal"
    internal_dir.mkdir()
    override = internal_dir / "debug.html"
    override.write_text("USER OVERRIDE: {{ error_type }}")

    app, environ, start_response = setup(templates_dirs=[str(tmp_path)])

    @app.route("/")
    def index(request):
        return TemplateResponse(
            request, "_internal/debug.html", context={"error_type": "ValueError"}
        )

    body = b"".join(app(environ, start_response)).decode()
    assert body == "USER OVERRIDE: ValueError"


def test_user_template_dirs_keep_priority_order(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "page.html").write_text("FROM FIRST")
    (second / "page.html").write_text("FROM SECOND")

    app, environ, start_response = setup(templates_dirs=[str(first), str(second)])

    @app.route("/")
    def index(request):
        return TemplateResponse(request, "page.html")

    body = b"".join(app(environ, start_response)).decode()
    assert body == "FROM FIRST"


def test_missing_template_raises_template_not_found():
    app, _environ, _start_response = setup()

    with pytest.raises(TemplateNotFound):
        app.template_loader.get_template("definitely_missing.html")


def test_view_returns_none():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        pass

    with pytest.raises(NoResponseError):
        assert app(environ, start_response) == [b"None"]


def test_exploding_view():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        raise SpiderwebNetworkException("Boom!")

    assert app(environ, start_response) == [
        b"Something went wrong.\n\nCode: Boom!\n\nMsg: None\n\nDesc: None"
    ]


def test_missing_view():
    app, environ, start_response = setup()

    assert app(environ, start_response) == [b'{"error": "Route `/` not found"}']


def test_missing_view_with_custom_404():
    app, environ, start_response = setup()

    @app.error(404)
    def custom_404(request):
        return HttpResponse("Custom 404")

    assert app(environ, start_response) == [b"Custom 404"]


def test_duplicate_error_view():
    app, _environ, _start_response = setup()

    @app.error(404)
    def custom_404(request): ...

    with pytest.raises(ConfigError):

        @app.error(404)
        def custom_404(request): ...


def test_missing_view_with_custom_404_alt():

    def custom_404(request):
        return HttpResponse("Custom 404 2")

    app, environ, start_response = setup(error_routes={404: custom_404})

    assert app(environ, start_response) == [b"Custom 404 2"]


def test_getting_nonexistent_error_view():
    app, _environ, _start_response = setup()

    assert app.get_error_route(10101).__name__ == "http500"


def test_view_gets_name():
    app, _environ, _start_response = setup()

    @app.route("/", name="asdfasdf")
    def index(request): ...

    assert next(v for k, v in app._routes.items())["name"] == "asdfasdf"


def test_view_can_be_reversed():
    app, _environ, _start_response = setup()

    @app.route("/", name="asdfasdf")
    def index(request): ...

    @app.route("/<int:hi>", name="qwer")
    def index2(request, hi): ...

    assert app.reverse("asdfasdf") == "/"
    assert app.reverse("asdfasdf", {"id": 1}) == "/"
    assert app.reverse("asdfasdf", {"id": 1}, query={"key": "value"}) == "/?key=value"

    assert app.reverse("qwer", {"hi": 1}) == "/1"
    assert app.reverse("qwer", {"hi": 1}, query={"key": "value"}) == "/1?key=value"


def test_reversed_views_explode_when_missing_all_args():
    app, _environ, _start_response = setup()

    @app.route("/<int:hi>", name="qwer")
    def index(request, hi): ...

    with pytest.raises(SpiderwebException):
        app.reverse("qwer")


def test_reversed_views_explode_when_missing_some_args():
    app, _environ, _start_response = setup()

    @app.route("/<int:hi>/<str:bye>", name="qwer")
    def index(request, hi, bye): ...

    with pytest.raises(SpiderwebException):
        app.reverse("qwer", {"hi": 1})


def test_reverse_nonexistent_view():
    app, _environ, _start_response = setup()

    with pytest.raises(ReverseNotFound):
        app.reverse("qwer")


def test_setting_content_type_header():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        resp = HttpResponse("Hello, World!", headers={"content-type": "text/html"})
        return resp

    response = app(environ, start_response)
    assert response == [b"Hello, World!"]
    assert start_response.get_headers()["content-type"] == "text/html"


def test_httpresponse_str_returns_body():
    resp = HttpResponse("Hello, World!")
    assert str(resp) == "Hello, World!"


def test_template_response_with_no_templates_raises_errors():
    app, environ, start_response = setup()

    @app.route("/")
    def index(request):
        return TemplateResponse(request, "")

    with pytest.raises(GeneralException) as exc:
        app(environ, start_response)

    assert (
        str(exc.value) == "GeneralException() - TemplateResponse requires a template."
    )


def test_template_response_with_no_template_dirs():

    template = TemplateResponse("", "test.html")

    with pytest.raises(GeneralException) as exc:
        template.render()

    assert str(exc.value) == (
        "GeneralException() - TemplateResponse has no loader. Render it through the"
        " server or call set_template_loader() first."
    )


def test_file_response():
    resp = FileResponse("spiderweb/tests/staticfiles/file_for_testing_fileresponse.txt")
    assert resp.headers["content-type"] == "text/plain"
    assert resp.render() == [b"hi"]


def test_requesting_static_file():
    app, environ, start_response = setup(
        staticfiles_dirs=["spiderweb/tests/staticfiles"], debug=True
    )

    environ["PATH_INFO"] = "/static/file_for_testing_fileresponse.txt"

    assert app(environ, start_response) == [b"hi"]


def test_requesting_nonexistent_static_file():
    app, environ, start_response = setup(
        staticfiles_dirs=["spiderweb/tests/staticfiles"], debug=True
    )

    environ["PATH_INFO"] = "/static/does_not_exist.txt"

    # debug mode: a raised NotFound renders the debug error page with its own 404 code
    body = b"".join(app(environ, start_response)).decode()
    assert start_response.status.startswith("404")
    assert "NotFound" in body
    assert "Traceback" in body


def test_static_file_with_unsafe_path():
    app, environ, start_response = setup(
        staticfiles_dirs=["spiderweb/tests/staticfiles"], debug=True
    )

    environ["PATH_INFO"] = "/static/../__init__.py"

    body = b"".join(app(environ, start_response)).decode()
    assert start_response.status.startswith("404")
    assert "NotFound" in body
    assert "Traceback" in body


def _debug_app(tmp_path, monkeypatch, **kwargs):
    """Build a debug router rooted at tmp_path so file routes use a known root."""
    from spiderweb import SpiderwebRouter

    monkeypatch.setattr(SpiderwebRouter, "get_caller_filepath", lambda self: tmp_path)
    kwargs.setdefault("db", str(tmp_path / "sw.db"))
    return setup(**kwargs)


def test_static_file_with_absolute_path_returns_404(tmp_path, monkeypatch):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")

    app, environ, start_response = _debug_app(
        tmp_path, monkeypatch, staticfiles_dirs=["static"], debug=True
    )
    environ["PATH_INFO"] = f"/static//{secret}"

    app(environ, start_response)
    assert start_response.status.startswith("404")


def test_static_file_with_parent_path_returns_404(tmp_path, monkeypatch):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (tmp_path / "secret.txt").write_text("secret")

    app, environ, start_response = _debug_app(
        tmp_path, monkeypatch, staticfiles_dirs=["static"], debug=True
    )
    environ["PATH_INFO"] = "/static/../secret.txt"

    app(environ, start_response)
    assert start_response.status.startswith("404")


def test_static_file_with_escaping_symlink_returns_404(tmp_path, monkeypatch):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    (static_dir / "evil.txt").symlink_to(secret)

    app, environ, start_response = _debug_app(
        tmp_path, monkeypatch, staticfiles_dirs=["static"], debug=True
    )
    environ["PATH_INFO"] = "/static/evil.txt"

    app(environ, start_response)
    assert start_response.status.startswith("404")


def test_static_file_valid_path_still_served(tmp_path, monkeypatch):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "ok.txt").write_text("hi")

    app, environ, start_response = _debug_app(
        tmp_path, monkeypatch, staticfiles_dirs=["static"], debug=True
    )
    environ["PATH_INFO"] = "/static/ok.txt"

    assert app(environ, start_response) == [b"hi"]


def test_media_file_served_from_media_root(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    (media_dir / "upload.txt").write_text("media-hi")
    # same filename in the static root must not be what gets served
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "upload.txt").write_text("static-hi")

    app, environ, start_response = _debug_app(
        tmp_path,
        monkeypatch,
        staticfiles_dirs=["static"],
        media_dir="media",
        debug=True,
    )
    environ["PATH_INFO"] = "/media/upload.txt"

    assert app(environ, start_response) == [b"media-hi"]


def test_media_file_with_absolute_path_returns_404(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")

    app, environ, start_response = _debug_app(
        tmp_path, monkeypatch, media_dir="media", debug=True
    )
    environ["PATH_INFO"] = f"/media//{secret}"

    app(environ, start_response)
    assert start_response.status.startswith("404")


def test_media_file_with_parent_path_returns_404(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    (tmp_path / "secret.txt").write_text("secret")

    app, environ, start_response = _debug_app(
        tmp_path, monkeypatch, media_dir="media", debug=True
    )
    environ["PATH_INFO"] = "/media/../secret.txt"

    app(environ, start_response)
    assert start_response.status.startswith("404")


def test_media_file_with_escaping_symlink_returns_404(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    (media_dir / "evil.txt").symlink_to(secret)

    app, environ, start_response = _debug_app(
        tmp_path, monkeypatch, media_dir="media", debug=True
    )
    environ["PATH_INFO"] = "/media/evil.txt"

    app(environ, start_response)
    assert start_response.status.startswith("404")
