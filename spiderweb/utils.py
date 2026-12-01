import importlib
import json
import os
import re
import secrets
import string
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING

from spiderweb.exceptions import PayloadTooLarge

if TYPE_CHECKING:
    from spiderweb.request import Request


VALID_CHARS = string.ascii_letters + string.digits


def import_by_string(name):
    mod_name, klass_name = name.rsplit(".", 1)
    module = importlib.import_module(mod_name)
    klass = getattr(module, klass_name)
    return klass


def is_safe_path(path: str) -> bool:
    # this cannot possibly catch all issues
    return ".." not in str(path)


def resolve_within_root(root: str | Path, filename: str) -> Path | None:
    """Resolve `filename` against `root`, returning the path only if it stays
    inside `root`. Returns None for absolute filenames or any path that
    escapes the root, including through parent components or symlinks.
    """
    if not filename or os.path.isabs(filename):
        return None
    resolved_root = Path(root).resolve()
    candidate = (resolved_root / filename).resolve()
    try:
        candidate.relative_to(resolved_root)
    except ValueError:
        return None
    return candidate


def check_request_body_size(server, size: int) -> None:
    """Raise PayloadTooLarge if size exceeds the server's max_request_body_size.

    Single enforcement point shared by the WSGI (Request) and ASGI handlers.
    A missing server or a limit of None disables the check.
    """
    max_body = getattr(server, "max_request_body_size", None)
    if max_body is not None and size > max_body:
        raise PayloadTooLarge(
            f"Request body of {size} bytes exceeds the"
            f" max_request_body_size limit of {max_body} bytes."
        )


def get_http_status_by_code(code: int) -> str | None:
    """
    Get the full HTTP status code required by WSGI by code.

    Example:
        >>> get_http_status_by_code(200)
        '200 OK'
    """
    resp = HTTPStatus(code)
    if resp:
        return f"{resp.value} {resp.phrase}"
    return None


def is_form_request(request: "Request") -> bool:
    return (
        "Content-Type" in request.headers
        and request.headers["Content-Type"] == "application/x-www-form-urlencoded"
    )


# https://stackoverflow.com/a/7839576
def get_client_address(environ: dict) -> str:
    try:
        return environ["HTTP_X_FORWARDED_FOR"].split(",")[-1].strip()
    except KeyError:
        return environ.get("REMOTE_ADDR", "unknown")


def generate_key(length=64):
    return "".join(secrets.choice(VALID_CHARS) for _ in range(length))


def is_jsonable(data: str) -> bool:
    try:
        json.dumps(data)
        return True
    except (TypeError, OverflowError):
        return False


class Headers(dict):
    # special dict that forces lowercase and snake_case for all keys
    def __getitem__(self, key):
        key = key.replace("-", "_")
        try:
            regular = super().__getitem__(key.lower())
        except KeyError:
            regular = None
        try:
            http_version = super().__getitem__(f"http_{key.lower()}")
        except KeyError:
            http_version = None
        return regular or http_version

    def __contains__(self, item):
        item = item.lower().replace("-", "_")

        regular = super().__contains__(item)
        http = super().__contains__(f"http_{item}")

        return regular or http

    def __setitem__(self, key, value):
        return super().__setitem__(key.lower().replace("-", "_"), value)

    def get(self, key, default=None):
        key = key.replace("-", "_")
        regular = super().get(key.lower(), default)
        http_version = super().get(f"http_{key.lower()}", default)
        return regular or http_version

    def setdefault(self, key, default=None):
        return super().setdefault(key.lower(), default)


def convert_url_to_regex(url: str | re.Pattern) -> re.Pattern:
    if isinstance(url, re.Pattern):
        return url
    url = url.replace(".", "\\.")
    url = url.replace("*", ".+")
    return re.compile(url)
