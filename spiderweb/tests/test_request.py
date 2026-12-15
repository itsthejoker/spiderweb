import io
import json
from urllib.parse import urlencode

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from spiderweb.exceptions import ConfigError
from spiderweb.response import HttpResponse, JsonResponse
from spiderweb.tests.helpers import setup

pytestmark = [pytest.mark.xdist_group(name="shared_db"), pytest.mark.usefixtures("db")]


@given(
    st.dictionaries(
        st.text(min_size=1),
        st.lists(st.text(min_size=1), min_size=1, max_size=4),
        min_size=1,
        max_size=5,
    )
)
@example({"q": ["a+b", "tea & coffee", "a+b"], "page": ["2"]})
def test_query_string_populates_request_get(params):
    app, environ, start_response = setup()

    @app.route("/search")
    def search(request):
        return JsonResponse(data=dict(request.GET))

    environ["PATH_INFO"] = "/search"
    environ["QUERY_STRING"] = urlencode(params, doseq=True)
    environ["REQUEST_METHOD"] = "GET"

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    body = json.loads(b"".join(body_iter).decode())
    assert body == params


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


@pytest.mark.parametrize(
    "length,status",
    [("-1", 400), ("abc", 400), ("+1", 400), (" 1", 400), ("１", 400), ("5", 413)],
)
def test_invalid_framing_rejected_before_read(length, status):
    app, environ, start_response = setup(max_request_body_size=4)
    _post_environ(environ, b"unused")
    environ["CONTENT_LENGTH"] = length
    b"".join(app(environ, start_response))
    assert start_response.status.startswith(str(status))
    assert environ["wsgi.input"].tell() == 0


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
    ],
)
def test_truncated_body_returns_400(content_type):
    app, environ, start_response = setup(max_request_body_size=4)
    _post_environ(environ, b"a=b", content_type)
    environ["CONTENT_LENGTH"] = "4"
    b"".join(app(environ, start_response))
    assert start_response.status.startswith("400")


@pytest.mark.parametrize(
    "content_type", ["text/plain", "application/x-www-form-urlencoded"]
)
@pytest.mark.parametrize("length", [None, "", "0", "3"])
def test_reads_stop_at_declared_length(content_type, length):
    app, environ, start_response = setup(max_request_body_size=3)

    class ShortReads(io.BytesIO):
        def read(self, size):
            assert 0 < size <= int(length or 0) - self.tell()
            return super().read(1)

    @app.route("/")
    def echo(request):
        return HttpResponse(request.content or request.POST.get("a", ""))

    _post_environ(environ, b"", content_type)
    environ["wsgi.input"] = ShortReads(b"a=bextra")
    if length is None:
        del environ["CONTENT_LENGTH"]
    else:
        environ["CONTENT_LENGTH"] = length
    body = b"".join(app(environ, start_response))
    assert start_response.status.startswith("200")
    assert environ["wsgi.input"].tell() == int(length or 0)
    expected = b"a=b" if content_type == "text/plain" else b"b"
    assert body == (expected if length == "3" else b"")


@given(st.binary(min_size=1, max_size=1024))
def test_body_one_byte_over_limit_returns_413(payload):
    app, environ, start_response = setup(max_request_body_size=len(payload) - 1)

    @app.route("/upload", allowed_methods=["POST"])
    def upload(request):
        return HttpResponse("ok")

    environ["PATH_INFO"] = "/upload"
    _post_environ(environ, payload)

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("413")
    assert b"413" in b"".join(body_iter)


@given(st.text(min_size=1), st.integers(min_value=0, max_value=1024))
@example("café", 0)
def test_body_at_or_below_limit_round_trips(text, spare_bytes):
    payload = text.encode()
    app, environ, start_response = setup(
        max_request_body_size=len(payload) + spare_bytes
    )

    @app.route("/upload", allowed_methods=["POST"])
    def upload(request):
        return HttpResponse(request.content)

    environ["PATH_INFO"] = "/upload"
    _post_environ(environ, payload, "text/plain")

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    assert b"".join(body_iter) == payload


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


@given(st.integers(max_value=-1) | st.text() | st.floats() | st.booleans())
@example("100")
def test_max_request_body_size_invalid_values_raise(value):
    app, _, _ = setup()
    with pytest.raises(ConfigError):
        app.max_request_body_size = value


@given(st.none() | st.integers(min_value=0))
@example(0)
def test_max_request_body_size_accepts_valid_limits(limit):
    app, _, _ = setup()
    app.max_request_body_size = limit
    assert app.max_request_body_size == limit
