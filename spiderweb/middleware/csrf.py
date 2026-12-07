import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from ipaddress import ip_address
from urllib.parse import urlsplit

from markupsafe import Markup

from spiderweb.exceptions import ConfigError, CSRFError
from spiderweb.middleware import SpiderwebMiddleware
from spiderweb.request import Request
from spiderweb.response import HttpResponse
from spiderweb.server_checks import ServerCheck


def _parse_origin(
    origin: str, *, allow_subdomains: bool = False
) -> tuple[str, str, int, bool] | None:
    if not isinstance(origin, str) or not origin:
        return None
    if any(ord(character) <= 32 or ord(character) >= 127 for character in origin):
        return None
    if any(character in origin for character in "@\\?#%"):
        return None
    try:
        parsed = urlsplit(origin)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return None

    authority_host = f"[{hostname}]" if ":" in hostname else hostname
    port_suffix = parsed.netloc[len(authority_host) :]
    if parsed.netloc[: len(authority_host)].lower() != authority_host:
        return None
    if port_suffix and not re.fullmatch(r":[0-9]+", port_suffix):
        return None

    subdomains = allow_subdomains and hostname.startswith("*.")
    if subdomains:
        hostname = hostname[2:]
    if ":" in hostname:
        try:
            hostname = ip_address(hostname).compressed
        except ValueError:
            return None
    else:
        if len(hostname) > 253 or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in hostname.split(".")
        ):
            return None
        if subdomains:
            try:
                ip_address(hostname)
            except ValueError:
                pass
            else:
                return None
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, hostname, port, subdomains


class CheckForSessionMiddleware(ServerCheck):
    SESSION_MIDDLEWARE_NOT_FOUND = (
        "Session middleware is not enabled. It must be listed above"
        "CSRFMiddleware in the middleware list. Add"
        " 'spiderweb.middleware.sessions.SessionMiddleware' to your"
        " `middleware` list."
    )

    def check(self) -> Exception | None:
        if (
            "spiderweb.middleware.sessions.SessionMiddleware"
            not in self.server._middleware
        ):
            return ConfigError(self.SESSION_MIDDLEWARE_NOT_FOUND)


class VerifyCorrectMiddlewarePlacement(ServerCheck):
    SESSION_MIDDLEWARE_BELOW_CSRF = (
        "Session middleware is enabled, but must be listed above"
        " CSRFMiddleware in the middleware list."
    )

    def check(self) -> Exception | None:
        if (
            "spiderweb.middleware.sessions.SessionMiddleware"
            not in self.server._middleware
        ):
            # this is handled by CheckForSessionMiddleware
            return

        if self.server._middleware.index(
            "spiderweb.middleware.sessions.SessionMiddleware"
        ) > self.server._middleware.index("spiderweb.middleware.csrf.CSRFMiddleware"):
            return ConfigError(self.SESSION_MIDDLEWARE_BELOW_CSRF)


class VerifyCorrectFormatForTrustedOrigins(ServerCheck):
    CSRF_TRUSTED_ORIGINS_IS_LIST_OF_STR = (
        "The csrf_trusted_origins setting must be a sequence of HTTP(S) origin"
        " strings containing only a scheme, hostname, and optional port."
        " Only a leading '*.' hostname wildcard is supported."
    )

    def check(self) -> Exception | None:
        origins = self.server.csrf_trusted_origins
        if not isinstance(origins, Sequence) or isinstance(origins, (str, bytes)):
            return ConfigError(self.CSRF_TRUSTED_ORIGINS_IS_LIST_OF_STR)

        for item in origins:
            if _parse_origin(item, allow_subdomains=True) is None:
                return ConfigError(self.CSRF_TRUSTED_ORIGINS_IS_LIST_OF_STR)


class CSRFMiddleware(SpiderwebMiddleware):

    checks = [  # noqa: RUF012
        CheckForSessionMiddleware,
        VerifyCorrectMiddlewarePlacement,
        VerifyCorrectFormatForTrustedOrigins,
    ]

    CSRF_EXPIRY = 60 * 60  # 1 hour

    def _is_allowed_origin(self, request: Request, value: str | None) -> bool:
        origin = _parse_origin(value)
        if origin is None or not self.server.check_valid_host(request):
            return False
        request_scheme = request.environ.get("wsgi.url_scheme", "http")
        request_host = dict.get(request.headers, "http_host")
        if origin == _parse_origin(f"{request_scheme}://{request_host}"):
            return True
        scheme, hostname, port, _ = origin
        for trusted_origin in self.server.csrf_trusted_origins:
            trusted = _parse_origin(trusted_origin, allow_subdomains=True)
            if trusted is None:
                continue
            trusted_scheme, trusted_hostname, trusted_port, subdomains = trusted
            if scheme != trusted_scheme or port != trusted_port:
                continue
            if subdomains:
                if hostname.endswith(f".{trusted_hostname}"):
                    return True
            elif hostname == trusted_hostname:
                return True
        return False

    def is_trusted_origin(self, request) -> bool:
        return self._is_allowed_origin(
            request, dict.get(request.headers, "http_origin")
        )

    def _is_valid_referer(self, request: Request) -> bool:
        referer = dict.get(request.headers, "http_referer")
        if not isinstance(referer, str) or not referer:
            return False
        if any(ord(character) <= 32 or character == "\\" for character in referer):
            return False
        try:
            parsed = urlsplit(referer)
        except ValueError:
            return False
        if parsed.scheme != "https":
            return False
        return self._is_allowed_origin(request, f"{parsed.scheme}://{parsed.netloc}")

    def process_request(self, request: Request) -> HttpResponse | None:
        if request.method in {"GET", "HEAD", "OPTIONS", "TRACE"}:
            return None
        if getattr(request.handler, "csrf_exempt", False) is True:
            return None

        if dict.__contains__(request.headers, "http_origin"):
            if not self.is_trusted_origin(request):
                raise CSRFError()
        elif request.environ.get(
            "wsgi.url_scheme"
        ) == "https" and not self._is_valid_referer(request):
            raise CSRFError()

        csrf_token = (
            request.headers.get("x-csrf-token")
            or request.GET.get("csrf_token")
            or request.POST.get("csrf_token")
        )
        if not self.is_csrf_valid(request, csrf_token):
            raise CSRFError()
        return None

    def process_response(self, request: Request, response: HttpResponse) -> None:
        token = self.get_csrf_token(request)
        # do we need it in both places?
        response.headers["x-csrf-token"] = token
        response.context |= {
            # Markup() marks this as trusted HTML so autoescaping renders the
            # input element intentionally instead of escaping it.
            "csrf_token": Markup(
                f"""<input type="hidden" name="csrf_token" value="{token}">"""
            ),
            "raw_csrf_token": token,  # in case they want to format it themselves
        }

    def get_csrf_token(self, request):
        # the session key should be here because we've processed the session first
        session_key = request._session["id"]
        return self.server.encrypt(
            f"{datetime.now().isoformat()!s}::{session_key}"
        ).decode(self.server.DEFAULT_ENCODING)

    def is_csrf_valid(self, request, key):
        try:
            decoded = self.server.decrypt(key)
            timestamp, session_key = decoded.split("::")
            if session_key != request._session["id"]:
                return False
            return not datetime.now() - timedelta(
                seconds=self.CSRF_EXPIRY
            ) > datetime.fromisoformat(timestamp)
        except Exception:  # noqa: BLE001
            return False
