from typing import ClassVar

from spiderweb.exceptions import ConfigError
from spiderweb.middleware import SpiderwebMiddleware
from spiderweb.request import Request
from spiderweb.response import HttpResponse
from spiderweb.server_checks import ServerCheck

VALID_X_FRAME_OPTIONS = ("DENY", "SAMEORIGIN")
VALID_REFERRER_POLICIES = (
    "no-referrer",
    "no-referrer-when-downgrade",
    "origin",
    "origin-when-cross-origin",
    "same-origin",
    "strict-origin",
    "strict-origin-when-cross-origin",
    "unsafe-url",
)


class CheckValidXFrameOptions(ServerCheck):
    def check(self):
        value = self.server.x_frame_options
        if value is not None and value not in VALID_X_FRAME_OPTIONS:
            raise ConfigError(
                f"`x_frame_options` must be one of {VALID_X_FRAME_OPTIONS} or None,"
                f" got {value!r}."
            )


class CheckValidReferrerPolicy(ServerCheck):
    def check(self):
        value = self.server.referrer_policy
        if value is not None and value not in VALID_REFERRER_POLICIES:
            raise ConfigError(
                f"`referrer_policy` must be one of {VALID_REFERRER_POLICIES} or None,"
                f" got {value!r}."
            )


class SecurityHeadersMiddleware(SpiderwebMiddleware):
    """Set standard security headers on every response.

    Headers already present on the response (e.g. set by the view) are never
    overridden. No ordering requirements: this middleware has no dependencies
    on other middleware and can be placed anywhere in the stack.
    """

    checks: ClassVar = [CheckValidXFrameOptions, CheckValidReferrerPolicy]

    def process_response(self, request: Request, response: HttpResponse) -> None:
        headers = {
            "x-content-type-options": "nosniff",
            "x-frame-options": self.server.x_frame_options,
            "referrer-policy": self.server.referrer_policy,
            "content-security-policy": self.server.content_security_policy,
            "strict-transport-security": self.server.strict_transport_security,
        }
        for name, value in headers.items():
            if value is not None and name not in response.headers:
                response.headers[name] = value
