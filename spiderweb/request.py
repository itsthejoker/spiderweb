import json
from urllib.parse import parse_qs, urlparse

from multipart import (
    MultiDict,
    MultipartPart,
    parse_form_data,
)
from multipart import (
    is_form_request as m_is_form_request,
)

from spiderweb.constants import DEFAULT_ENCODING
from spiderweb.exceptions import BadRequest
from spiderweb.files import MediaFile
from spiderweb.utils import Headers, check_request_body_size, get_client_address


def _content_length(value: str | int | None) -> int:
    if value is None or value == "":
        return 0
    if type(value) is int and value >= 0:
        return value
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise BadRequest("Invalid Content-Length")
    try:
        return int(value)
    except ValueError as exc:
        raise BadRequest("Invalid Content-Length") from exc


class _BodyReader:
    def __init__(self, stream, length: int):
        self.stream = stream
        self.remaining = length

    def read(self, size: int) -> bytes:
        needed = min(size, self.remaining)
        chunks = bytearray()
        while needed > 0:
            count = min(needed, 65536)
            chunk = self.stream.read(count)
            if not chunk or len(chunk) > count:
                raise BadRequest("Request body does not match Content-Length")
            chunks.extend(chunk)
            needed -= len(chunk)
            self.remaining -= len(chunk)
        return bytes(chunks)


class Request:
    def __init__(
        self,
        environ=None,
        content=None,
        headers=None,
        path=None,
        server=None,
        handler=None,
    ):
        self.environ = environ
        self.content: str = content
        self.method: str = environ["REQUEST_METHOD"]
        self.headers: dict[str, str] = headers if headers else {}
        self.path: str = path if path else environ["PATH_INFO"]
        self.url = urlparse(path)
        self.query_params = []
        self.server = server
        self.handler = handler  # the view function that will be called
        self.GET = MultiDict()
        self.POST = MultiDict()
        self.FILES = MultiDict()
        self.META = {}
        self.COOKIES = {}
        # only used for the session middleware
        self.SESSION = {}
        self._session: dict = {"new_session": False, "id": None}
        # only used for the pydantic middleware and only on POST requests
        self.validated_data = {}

        self.populate_headers()
        self.populate_meta()
        self.populate_cookies()

        self.GET.update(parse_qs(self.environ.get("QUERY_STRING") or ""))

        content_length = _content_length(environ.get("CONTENT_LENGTH"))
        check_request_body_size(self.server, content_length)
        if not content_length:
            return

        reader = _BodyReader(environ["wsgi.input"], content_length)
        if self.is_form_request():
            if self.method == "POST":
                self.POST, self.FILES = parse_form_data(
                    environ | {"wsgi.input": reader}
                )
            while reader.remaining:
                reader.read(65536)
            for key, value in self.FILES.items():
                if isinstance(value, MultipartPart):
                    self.FILES[key] = MediaFile(self.server, value)
        else:
            self.content = reader.read(content_length).decode(DEFAULT_ENCODING)

    def populate_headers(self) -> None:
        data = self.headers
        data |= {
            "content_type": self.environ.get("CONTENT_TYPE"),
            "content_length": self.environ.get("CONTENT_LENGTH"),
        }
        for k, v in self.environ.items():
            if k.startswith("HTTP_"):
                data[k] = v
        self.headers = Headers(**{k.lower(): v for k, v in data.items()})

    def populate_meta(self) -> None:
        # all caps fields are from WSGI, lowercase names
        # are custom
        fields = [
            "SERVER_PROTOCOL",
            "SERVER_SOFTWARE",
            "REQUEST_METHOD",
            "PATH_INFO",
            "QUERY_STRING",
            "REMOTE_HOST",
            "REMOTE_ADDR",
            "SERVER_NAME",
            "GATEWAY_INTERFACE",
            "SERVER_PORT",
            "CONTENT_LENGTH",
            "SCRIPT_NAME",
        ]
        for f in fields:
            self.META[f] = self.environ.get(f)
        for f in self.environ:
            if f.startswith("HTTP_"):
                self.META[f] = self.environ[f]
        self.META["client_address"] = get_client_address(self.environ)

    def populate_cookies(self) -> None:
        cookies_header = self.environ.get("HTTP_COOKIE")
        if not cookies_header:
            return
        cookies: dict[str, str] = {}
        # Split on ';' and be tolerant of optional spaces and malformed segments
        for segment in cookies_header.split(";"):
            part = segment.strip()
            if not part:
                continue
            if "=" not in part:
                # Ignore flag-like segments that don't conform to name=value
                continue
            name, _, value = part.partition("=")  # only split on first '='
            cookies[name.strip()] = value.strip()
        self.COOKIES = cookies

    def json(self):
        return json.loads(self.content)

    def is_form_request(self) -> bool:
        return m_is_form_request(self.environ)
