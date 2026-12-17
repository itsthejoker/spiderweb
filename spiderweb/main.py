import atexit
import functools
import inspect
import logging
import os
import re
import traceback
from collections.abc import Callable, Sequence
from logging import Logger
from pathlib import Path
from threading import Thread
from typing import Literal
from wsgiref.simple_server import WSGIServer

from jinja2 import BaseLoader
from sqlalchemy import create_engine
from sqlalchemy import inspect as inspect_database
from sqlalchemy.engine import Engine

from spiderweb.cache import BaseCache, CacheMixin
from spiderweb.constants import (
    DEFAULT_ALLOWED_METHODS,
    DEFAULT_CORS_ALLOW_HEADERS,
    DEFAULT_CORS_ALLOW_METHODS,
    DEFAULT_ENCODING,
    DEFAULT_MAX_REQUEST_BODY_SIZE,
)
from spiderweb.db import Base, create_session_factory, create_sqlite_engine
from spiderweb.debug import debug_error_response
from spiderweb.default_views import (
    http403,  # noqa: F401
    http404,  # noqa: F401
    http405,  # noqa: F401
    http500,  # noqa: F401
    send_file,
    send_media_file,
)
from spiderweb.exceptions import (
    APIError,
    ConfigError,
    NoResponseError,
    NotFound,
    SpiderwebException,
    SpiderwebNetworkException,
)
from spiderweb.hosts import compile_allowed_hosts, is_allowed_host
from spiderweb.jinja_core import SpiderwebEnvironment, create_template_environment
from spiderweb.local_server import LocalServerMixin
from spiderweb.middleware import MiddlewareMixin
from spiderweb.request import Request
from spiderweb.response import HttpResponse, TemplateResponse
from spiderweb.routes import RoutesMixin
from spiderweb.secrets import FernetMixin
from spiderweb.utils import (
    get_http_status_by_code,
    permits_content_length,
    permits_response_body,
)

console_logger = logging.getLogger(__name__)
# Configure only our own logger — never call logging.basicConfig(), which
# would mutate the root logger and affect the host application's logging.
if not console_logger.handlers:
    console_logger.addHandler(logging.StreamHandler())
if console_logger.level == logging.NOTSET:
    console_logger.setLevel(logging.INFO)


class SpiderwebRouter(
    LocalServerMixin, MiddlewareMixin, RoutesMixin, FernetMixin, CacheMixin
):
    def __init__(
        self,
        *,
        base_dir: str | Path | None = None,
        addr: str | None = None,
        port: int | None = None,
        allowed_hosts: Sequence[str | re.Pattern] | None = None,
        cache: BaseCache | None = None,
        cache_ttl: float | None = None,
        cors_allowed_origins: Sequence[str] | None = None,
        cors_allowed_origin_regexes: Sequence[str] | None = None,
        cors_allow_all_origins: bool = False,
        cors_urls_regex: str | re.Pattern[str] = r"^.*$",
        cors_allow_methods: Sequence[str] | None = None,
        cors_allow_headers: Sequence[str] | None = None,
        cors_expose_headers: Sequence[str] | None = None,
        cors_preflight_max_age: int = 86400,
        cors_allow_credentials: bool = False,
        cors_allow_private_network: bool = False,
        csrf_trusted_origins: Sequence[str] | None = None,
        db: Engine | str | None = None,
        debug: bool = False,
        gzip_compression_level: int = 6,
        gzip_minimum_response_length: int = 500,
        x_frame_options: str | None = "DENY",
        referrer_policy: str | None = "strict-origin-when-cross-origin",
        content_security_policy: str | None = None,
        strict_transport_security: str | None = None,
        templates_dirs: Sequence[str | Path] | None = None,
        middleware: Sequence[str] | None = None,
        append_slash: bool = False,
        staticfiles_dirs: Sequence[str | Path] | str | Path | None = None,
        static_url: str = "static",
        media_dir: str | Path | None = None,
        media_url: str = "media",
        routes: (
            Sequence[tuple[str, Callable] | tuple[str, Callable, dict]] | None
        ) = None,
        error_routes: dict[int, Callable] | None = None,
        secret_key: str | bytes | None = None,
        session_max_age: int = 60 * 60 * 24 * 14,  # 2 weeks
        session_cookie_name: str = "swsession",
        session_cookie_secure: bool = False,  # should be true if serving over HTTPS
        session_cookie_http_only: bool = True,
        session_cookie_same_site: Literal["strict", "lax", "none"] = "lax",
        session_cookie_path: str = "/",
        on_startup: list[Callable] | None = None,
        on_shutdown: list[Callable] | None = None,
        max_request_body_size: (
            int | None
        ) = DEFAULT_MAX_REQUEST_BODY_SIZE,  # None disables the limit
        log: Logger | None = None,
        **kwargs,
    ):
        self.BASE_DIR = (
            Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()
        )
        self._routes = {}
        self._converters = {}
        self.routes = routes
        self._error_routes = {}
        self.error_routes = error_routes
        self.addr = addr if addr else "localhost"
        self.port = port if port else 8000
        self.server_address = (self.addr, self.port)
        self.append_slash = append_slash
        self.fix_route_starting_slash = True
        self.templates_dirs = (
            [self.BASE_DIR / directory for directory in templates_dirs]
            if templates_dirs is not None
            else None
        )
        if isinstance(staticfiles_dirs, (str, Path)):
            staticfiles_dirs = [staticfiles_dirs]
        self.staticfiles_dirs = (
            [self.BASE_DIR / directory for directory in staticfiles_dirs]
            if staticfiles_dirs is not None
            else None
        )
        self.media_dir = self.BASE_DIR / media_dir if media_dir else None
        self.static_url = static_url
        self.media_url = media_url
        self._middleware: list[str] = middleware or []
        self.middleware: list[Callable] = []
        if secret_key is None:
            secret_key = os.environ.get("SPIDERWEB_SECRET_KEY")
        self.secret_key = self.generate_key() if secret_key is None else secret_key
        self._allowed_hosts = ["*"] if allowed_hosts is None else allowed_hosts
        self.allowed_hosts = compile_allowed_hosts(self._allowed_hosts)

        self.cors_allowed_origins = cors_allowed_origins or []
        self.cors_allowed_origin_regexes = cors_allowed_origin_regexes or []
        self.cors_allow_all_origins = cors_allow_all_origins
        self.cors_urls_regex = cors_urls_regex
        self.cors_allow_methods = cors_allow_methods or DEFAULT_CORS_ALLOW_METHODS
        self.cors_allow_headers = cors_allow_headers or DEFAULT_CORS_ALLOW_HEADERS
        self.cors_expose_headers = cors_expose_headers or []
        self.cors_preflight_max_age = cors_preflight_max_age
        self.cors_allow_credentials = cors_allow_credentials
        self.cors_allow_private_network = cors_allow_private_network

        self._csrf_trusted_origins = (
            [] if csrf_trusted_origins is None else csrf_trusted_origins
        )
        self.csrf_trusted_origins = self._csrf_trusted_origins

        self.gzip_compression_level = gzip_compression_level
        self.gzip_minimum_response_length = gzip_minimum_response_length

        self.x_frame_options = x_frame_options
        self.referrer_policy = referrer_policy
        self.content_security_policy = content_security_policy
        self.strict_transport_security = strict_transport_security

        self.debug = debug

        self.extra_data = kwargs

        # session middleware
        self.session_max_age = session_max_age
        self.session_cookie_name = session_cookie_name
        self.session_cookie_secure = session_cookie_secure
        self.session_cookie_http_only = session_cookie_http_only
        self.session_cookie_same_site = session_cookie_same_site
        self.session_cookie_path = session_cookie_path

        self.on_startup = on_startup or []
        self.on_shutdown = on_shutdown or []
        self.max_request_body_size = max_request_body_size

        self.DEFAULT_ENCODING = DEFAULT_ENCODING
        self.DEFAULT_ALLOWED_METHODS = DEFAULT_ALLOWED_METHODS
        self.log: logging.Logger = log if log else console_logger
        self._management_commands: dict[str, Callable] = {}

        # for using .start() and .stop()
        self._thread: Thread | None = None
        self._server: WSGIServer | None = None

        try:
            self.init_fernet()
        except (TypeError, ValueError):
            raise ConfigError(
                "secret_key must be a valid Fernet key. Use Fernet.generate_key()."
            ) from None
        self.init_middleware()
        if (
            secret_key is None
            and "spiderweb.middleware.csrf.CSRFMiddleware" in self._middleware
        ):
            self.log.warning(
                "Using a temporary secret_key. CSRF tokens will not survive restarts "
                "or work across independent workers. Set SPIDERWEB_SECRET_KEY or "
                "pass the same persistent secret_key to every worker."
            )

        # Database setup (SQLAlchemy)
        if isinstance(db, Engine):
            self.db_engine = db
        elif isinstance(db, str):
            # treat as URL if it looks like one, otherwise as a filesystem path
            if "://" in db:
                self.db_engine = create_engine(db, future=True)
            else:
                self.db_engine = create_sqlite_engine(self.BASE_DIR / db)
        else:
            self.db_engine = create_sqlite_engine(self.BASE_DIR / "spiderweb.db")

        self.db_session_factory = create_session_factory(self.db_engine)
        # Ensure engine is disposed at process exit to avoid ResourceWarning under coverage
        atexit.register(self.db_engine.dispose)
        self.init_cache(cache, cache_ttl)

        if self.routes:
            self.add_routes()

        if self.error_routes:
            self.add_error_routes()

        template_env_args = {
            "server": self,
            "extensions": [
                "spiderweb.jinja_extensions.StaticFilesExtension",
                "spiderweb.jinja_extensions.UrlExtension",
            ],
        }

        self.template_loader = create_template_environment(
            self,
            templates_dirs=self.templates_dirs,
            extensions=template_env_args["extensions"],
        )
        self.string_loader = SpiderwebEnvironment(
            loader=BaseLoader(), **template_env_args
        )

        if self.staticfiles_dirs:
            for static_dir in self.staticfiles_dirs:
                if not static_dir.exists():
                    self.log.error(
                        f"Static files directory '{static_dir!s}' does not exist."
                    )
                    raise ConfigError
            if self.debug:
                # We don't need a log message here because this is the expected behavior
                self.add_route(rf"/{self.static_url}/<path:filename>", send_file)
            else:
                self.log.warning(
                    "`staticfiles_dirs` is set, but `debug` is set to FALSE. Static"
                    " files will not be served."
                )

        if self.media_dir:
            if not self.media_dir.exists():
                self.log.error(
                    f"Media directory '{self.media_dir!s}' does not exist. Creating."
                )
                os.makedirs(self.media_dir)
            if self.debug:
                self.add_route(rf"/{self.media_url}/<path:filename>", send_media_file)
            else:
                self.log.warning(
                    "`media_dir` is set, but `debug` is set to FALSE."
                    " Media files will not be served."
                )

        # finally, run the startup checks to verify everything is correct and happy.
        self.log.info("Run startup checks...")
        self.run_middleware_checks()

    @functools.cached_property
    def asgi_app(self):
        from spiderweb.asgi import ASGIHandler

        return ASGIHandler(self)

    @property
    def max_request_body_size(self) -> int | None:
        return self._max_request_body_size

    @max_request_body_size.setter
    def max_request_body_size(self, value: int | None) -> None:
        if value is not None and (
            not isinstance(value, int) or isinstance(value, bool) or value < 0
        ):
            raise ConfigError(
                "max_request_body_size must be a non-negative integer or None"
                " (None disables the limit)."
            )
        self._max_request_body_size = value

    def fire_response(
        self, start_response, request: Request, resp: HttpResponse
    ) -> list[bytes]:
        try:
            rendered_output = resp.render()
            final_output = self.post_process_middleware(request, resp, rendered_output)

            status_code = resp.status_code
            status = get_http_status_by_code(status_code)
            wire_headers = {
                key.replace("_", "-"): value for key, value in resp.headers.items()
            }
            if not permits_content_length(status_code):
                wire_headers.pop("content-length", None)
            cookies = wire_headers.pop("set-cookie", [])
            varies = wire_headers.pop("vary", [])
            headers = [(key, str(value)) for key, value in wire_headers.items()]
            headers.extend(("set-cookie", str(cookie)) for cookie in cookies)
            headers.extend(("vary", str(value)) for value in varies)

            if not isinstance(final_output, list):
                final_output = [final_output]
            encoded_resp = []
            for chunk in final_output:
                if isinstance(chunk, str):
                    chunk = chunk.encode(DEFAULT_ENCODING)
                if not isinstance(chunk, bytes):
                    raise TypeError("WSGI response chunks must be bytes or text")
                encoded_resp.append(chunk)
            self.store_cached_response(request, resp)
        except Exception:
            self.log.exception("Failed to prepare WSGI response")
            status_code = 500
            status = get_http_status_by_code(status_code)
            headers = [("Content-Type", "text/plain; charset=utf-8")]
            encoded_resp = [b"Internal Server Error"]

        start_response(status, headers)
        return (
            encoded_resp if permits_response_body(request.method, status_code) else []
        )

    def get_request(self, environ):
        return Request(
            content="",
            environ=environ,
            server=self,
        )

    def get_db_session(self):
        """Return a new SQLAlchemy session bound to the application's engine."""
        return self.db_session_factory()

    def create_tables(self) -> None:
        with self.db_engine.begin() as connection:
            if inspect_database(connection).has_table("alembic_version"):
                raise ConfigError(
                    "This database is managed by Alembic. Use 'web migrate' "
                    "instead of creating tables directly."
                )
            Base.metadata.create_all(connection)

    def command(self, name: str) -> Callable:
        """Register a custom management command callable for the CLI.

        The decorated function receives ``(app, args, extra)`` where *app* is
        this ``SpiderwebRouter`` instance, *args* is the parsed
        ``argparse.Namespace``, and *extra* is a list of any unrecognised
        command-line arguments.

        Usage::

            @app.command("seed")
            def seed_db(app, args, extra):
                with app.get_db_session() as session:
                    ...

        Then run it with::

            spiderweb --app mymodule:app seed
        """

        def decorator(fn: Callable) -> Callable:
            self._management_commands[name] = fn
            return fn

        return decorator

    def send_error_response(
        self,
        start_response,
        request: Request | None,
        e: SpiderwebNetworkException,
        *,
        method: str = "",
    ):
        try:
            status_code = e.code or 500
            try:
                status = get_http_status_by_code(status_code)
            except ValueError:
                # e.code isn't a valid HTTP status (e.g. a custom message)
                status_code = 500
                status = get_http_status_by_code(status_code)
            headers = [("Content-Type", "text/plain; charset=utf-8")]

            start_response(status, headers)
            if not permits_response_body(
                request.method if request else method, status_code
            ):
                return []

            resp = [
                f"Something went wrong.\n\nCode: {e.code}\n\nMsg: {e.msg}\n\nDesc: {e.desc}".encode(
                    DEFAULT_ENCODING
                )
            ]

            return resp
        except ConnectionAbortedError as err:
            if request is not None:
                self.log.error(f"{request.method} {request.path} : {err}")
            else:
                self.log.error(f"{err}")
            return HttpResponse(status_code=500)

    def prepare_and_fire_response(self, start_response, request, resp) -> list[bytes]:
        try:
            if not isinstance(resp, HttpResponse):
                self.log.error(
                    f"Views must return an HttpResponse instance, got {type(resp).__name__}."
                )
                resp = self.get_error_route(500)(request)
            if isinstance(resp, TemplateResponse):
                resp.set_template_loader(self.template_loader)
                resp.set_string_loader(self.string_loader)

            self.process_response_middleware(request, resp)
        except APIError as exc:
            if not self.debug:
                return self.send_error_response(start_response, request, exc)
            self.log.exception("Failed to process WSGI response")
            resp = debug_error_response(request, exc)
            resp.set_template_loader(self.template_loader)
            resp.set_string_loader(self.string_loader)
        except Exception:  # noqa: BLE001
            self.log.error(traceback.format_exc())
            resp = self.get_error_route(500)(request)

        return self.fire_response(start_response, request, resp)

    def check_valid_host(self, request) -> bool:
        return is_allowed_host(
            dict.get(request.headers, "http_host"), self.allowed_hosts
        )

    def __call__(self, environ, start_response, *args, **kwargs):
        """Entry point for WSGI apps."""
        try:
            request = self.get_request(environ)
        except SpiderwebNetworkException as e:
            return self.send_error_response(
                start_response, None, e, method=environ.get("REQUEST_METHOD", "")
            )
        try:
            handler, additional_args, allowed_methods = self.get_route(request.path)
        except NotFound:
            handler = self.get_error_route(404)
            additional_args = {}
            allowed_methods = DEFAULT_ALLOWED_METHODS
        request.handler = handler

        if not self.check_valid_host(request):
            handler = self.get_error_route(403)
            additional_args = {}
        elif request.method not in allowed_methods:
            # replace the potentially valid handler with the error route
            handler = self.get_405_handler(allowed_methods)
            additional_args = {}

        try:
            if not handler:
                raise SpiderwebNetworkException(404)
            resp = self.process_request_middleware(request)
            if not resp:
                resp = handler(request, **additional_args)
                if inspect.iscoroutine(resp):
                    resp = self._run_coroutine(resp)
                if resp is None:
                    raise NoResponseError(f"View {handler} returned None.")
        except SpiderwebNetworkException as e:
            if self.debug:
                self.log.error(traceback.format_exc())
                return self.prepare_and_fire_response(
                    start_response, request, debug_error_response(request, e)
                )
            return self.send_error_response(start_response, request, e)
        except SpiderwebException:
            # framework control-flow exceptions (e.g. GeneralException) keep
            # their existing behavior of propagating to the caller
            raise
        except Exception as e:  # noqa: BLE001
            self.log.error(traceback.format_exc())
            if self.debug:
                resp = debug_error_response(request, e)
            else:
                resp = self.get_error_route(500)(request)

        return self.prepare_and_fire_response(start_response, request, resp)
