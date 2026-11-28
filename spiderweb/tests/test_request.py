import io
import json

from spiderweb.response import HttpResponse, JsonResponse
from spiderweb.tests.helpers import setup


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
