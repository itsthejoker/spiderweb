import io
import json

import pytest

from spiderweb.response import HttpResponse, JsonResponse
from spiderweb.tests.helpers import setup

pytestmark = [pytest.mark.xdist_group(name="shared_db"), pytest.mark.usefixtures("db")]


def test_query_string_populates_request_get():
    app, environ, start_response = setup()

    @app.route("/search")
    def search(request):
        return JsonResponse(
            data={"q": request.GET.get("q"), "page": request.GET.get("page")}
        )

    environ["PATH_INFO"] = "/search"
    environ["QUERY_STRING"] = "q=hello&page=2"
    environ["REQUEST_METHOD"] = "GET"

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    body = json.loads(b"".join(body_iter).decode())
    assert body == {"q": ["hello"], "page": ["2"]}


def test_request_get_empty_without_query_string():
    app, environ, start_response = setup()

    @app.route("/plain")
    def plain(request):
        return HttpResponse(f"get={dict(request.GET)}")

    environ["PATH_INFO"] = "/plain"
    environ["QUERY_STRING"] = ""
    environ["REQUEST_METHOD"] = "GET"

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    assert b"".join(body_iter) == b"get={}"


def test_post_body_does_not_leak_into_get():
    app, environ, start_response = setup()

    @app.route("/echo", allowed_methods=["POST"])
    def echo(request):
        return JsonResponse(data={"get": dict(request.GET), "content": request.content})

    environ["PATH_INFO"] = "/echo"
    environ["QUERY_STRING"] = "src=url"
    environ["REQUEST_METHOD"] = "POST"
    environ["CONTENT_TYPE"] = "application/json"
    body = b'{"key": "value"}'
    environ["wsgi.input"] = io.BytesIO(body)
    environ["CONTENT_LENGTH"] = str(len(body))

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    resp = json.loads(b"".join(body_iter).decode())
    assert resp["get"] == {"src": ["url"]}
    assert resp["content"] == '{"key": "value"}'


def _post_environ(environ, body: bytes, content_type: str = "application/json"):
    environ["REQUEST_METHOD"] = "POST"
    environ["CONTENT_TYPE"] = content_type
    environ["wsgi.input"] = io.BytesIO(body)
    environ["CONTENT_LENGTH"] = str(len(body))
    return environ


def test_oversized_body_returns_413():
    app, environ, start_response = setup(max_request_body_size=10)

    @app.route("/upload", allowed_methods=["POST"])
    def upload(request):
        return HttpResponse("ok")

    environ["PATH_INFO"] = "/upload"
    _post_environ(environ, b"x" * 100)

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("413")
    assert b"413" in b"".join(body_iter)


def test_body_within_limit_still_works():
    app, environ, start_response = setup(max_request_body_size=100)

    @app.route("/upload", allowed_methods=["POST"])
    def upload(request):
        return HttpResponse(request.content)

    environ["PATH_INFO"] = "/upload"
    _post_environ(environ, b"x" * 50)

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    assert b"".join(body_iter) == b"x" * 50


def test_body_limit_disabled_when_none():
    app, environ, start_response = setup(max_request_body_size=None)

    @app.route("/upload", allowed_methods=["POST"])
    def upload(request):
        return HttpResponse(request.content)

    environ["PATH_INFO"] = "/upload"
    _post_environ(environ, b"x" * 100_000)

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    assert b"".join(body_iter) == b"x" * 100_000


def test_oversized_form_body_returns_413():
    app, environ, start_response = setup(max_request_body_size=10)

    @app.route("/form", allowed_methods=["POST"])
    def form(request):
        return HttpResponse("ok")

    boundary = "boundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="field"\r\n\r\n'
        f"{'x' * 100}\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    environ["PATH_INFO"] = "/form"
    _post_environ(
        environ, body, content_type=f"multipart/form-data; boundary={boundary}"
    )

    app(environ, start_response)
    assert start_response.status.startswith("413")


def test_max_request_body_size_settable_after_construction():
    app, environ, start_response = setup()
    app.max_request_body_size = 10

    @app.route("/upload", allowed_methods=["POST"])
    def upload(request):
        return HttpResponse("ok")

    environ["PATH_INFO"] = "/upload"
    _post_environ(environ, b"x" * 100)

    app(environ, start_response)
    assert start_response.status.startswith("413")


def test_max_request_body_size_invalid_values_raise():
    import pytest

    from spiderweb.exceptions import ConfigError

    app, _, _ = setup()
    for bad in (-1, "100", 1.5, True):
        with pytest.raises(ConfigError):
            app.max_request_body_size = bad
    # None and non-negative ints are valid
    app.max_request_body_size = None
    app.max_request_body_size = 0
