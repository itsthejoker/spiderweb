import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from spiderweb.constants import DEFAULT_ENCODING
from spiderweb.exceptions import ConfigError, ParseError
from spiderweb.response import (
    HttpResponse,
)
from spiderweb.tests.helpers import setup

pytestmark = [pytest.mark.xdist_group(name="shared_db"), pytest.mark.usefixtures("db")]


path_segments = st.text(
    st.characters(exclude_characters="/", codec="utf-8"), min_size=1
)


@given(path_segments)
def test_str_converter(text):
    app, environ, start_response = setup()

    @app.route("/<str:test_input>")
    def index(request, test_input: str):
        return HttpResponse(test_input)

    environ["PATH_INFO"] = f"/{text}"
    assert app(environ, start_response) == [bytes(text, DEFAULT_ENCODING)]


@given(path_segments)
def test_default_str_converter(text):
    app, environ, start_response = setup()

    @app.route("/<test_input>")
    def index(request, test_input: str):
        return HttpResponse(test_input)

    environ["PATH_INFO"] = f"/{text}"
    assert app(environ, start_response) == [bytes(text, DEFAULT_ENCODING)]


def test_unknown_converter():
    app, _environ, _start_response = setup()

    with pytest.raises(ParseError):

        @app.route("/<asdf:test_input>")
        def index(request, test_input: str):
            return HttpResponse(test_input)


def test_duplicate_route():
    app, _environ, _start_response = setup()

    @app.route("/")
    def index(request): ...

    with pytest.raises(ConfigError):

        @app.route("/")
        def index(request): ...


def test_url_with_double_underscore():
    app, _environ, _start_response = setup()

    with pytest.raises(ConfigError):

        @app.route("/<asdf:test__input>")
        def index(request, test_input: str):
            return HttpResponse(test_input)


@given(st.integers(min_value=0))
def test_int_converter(integer):
    app, environ, start_response = setup()

    @app.route("/<int:test_input>")
    def index(request, test_input: int):
        return HttpResponse(repr(test_input))

    environ["PATH_INFO"] = f"/{integer}"
    assert app(environ, start_response) == [bytes(str(integer), DEFAULT_ENCODING)]


@given(st.from_regex(r"[0-9]{1,20}\.[0-9]{1,20}", fullmatch=True))
@example("1.0000000000000002")
@example("0000.3")
def test_float_converter(number):
    app, environ, start_response = setup()

    @app.route("/<float:test_input>")
    def index(request, test_input: float):
        return HttpResponse(repr(test_input))

    environ["PATH_INFO"] = f"/{number}"
    assert app(environ, start_response) == [
        repr(float(number)).encode(DEFAULT_ENCODING)
    ]
