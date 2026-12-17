import asyncio
import inspect
import io
import sys
import traceback

from spiderweb.constants import DEFAULT_ALLOWED_METHODS, DEFAULT_ENCODING
from spiderweb.debug import debug_error_response
from spiderweb.exceptions import (
    BadRequest,
    NotFound,
    PayloadTooLarge,
    SpiderwebException,
    SpiderwebNetworkException,
)
from spiderweb.request import _content_length
from spiderweb.response import HttpResponse, TemplateResponse
from spiderweb.utils import (
    check_request_body_size,
    permits_content_length,
    permits_response_body,
)


def build_environ_from_asgi(scope: dict, body: bytes | bytearray) -> dict:
    """Convert an ASGI http scope + buffered body into a WSGI-compatible environ."""
    server = scope.get("server") or ("localhost", 8000)
    environ = {
        "REQUEST_METHOD": scope["method"].upper(),
        "SCRIPT_NAME": scope.get("root_path", ""),
        "PATH_INFO": scope["path"],
        "QUERY_STRING": scope.get("query_string", b"").decode("latin1"),
        "SERVER_NAME": server[0],
        "SERVER_PORT": str(server[1]),
        "SERVER_PROTOCOL": f"HTTP/{scope.get('http_version', '1.1')}",
        "wsgi.input": io.BytesIO(body),
        "wsgi.errors": sys.stderr,
        "wsgi.multithread": True,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
        "wsgi.url_scheme": scope.get("scheme", "http"),
        "GATEWAY_INTERFACE": "CGI/1.1",
    }
    client = scope.get("client")
    if client and client[0]:
        environ["REMOTE_ADDR"] = client[0]
        if len(client) > 1 and client[1] is not None:
            environ["REMOTE_PORT"] = str(client[1])
    for raw_name, raw_value in scope.get("headers", []):
        name = raw_name.decode("latin1").upper().replace("-", "_")
        value = raw_value.decode("latin1")
        if name == "CONTENT_TYPE":
            environ["CONTENT_TYPE"] = value
        elif name == "CONTENT_LENGTH":
            if "CONTENT_LENGTH" in environ:
                raise BadRequest("Multiple Content-Length headers")
            environ["CONTENT_LENGTH"] = value
        else:
            key = f"HTTP_{name}"
            # Per PEP 3333, repeated headers must be comma-joined (e.g. Cookie, Accept)
            if key in environ:
                environ[key] = environ[key] + ", " + value
            else:
                environ[key] = value
    environ.setdefault("CONTENT_LENGTH", str(len(body)))
    return environ


class ASGIHandler:
    def __init__(self, router) -> None:
        self._router = router

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await self._handle_lifespan(scope, receive, send)
        elif scope["type"] == "http":
            await self._handle_http(scope, receive, send)
        # websocket: not yet handled

    async def _handle_lifespan(self, scope, receive, send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    for cb in getattr(self._router, "on_startup", []):
                        if inspect.iscoroutinefunction(cb):
                            await cb()
                        else:
                            await asyncio.to_thread(cb)
                    await send({"type": "lifespan.startup.complete"})
                except Exception as e:  # noqa: BLE001
                    await send({"type": "lifespan.startup.failed", "message": str(e)})
                    return
            elif message["type"] == "lifespan.shutdown":
                try:
                    for cb in getattr(self._router, "on_shutdown", []):
                        if inspect.iscoroutinefunction(cb):
                            await cb()
                        else:
                            await asyncio.to_thread(cb)
                    await send({"type": "lifespan.shutdown.complete"})
                except Exception as e:  # noqa: BLE001
                    await send({"type": "lifespan.shutdown.failed", "message": str(e)})
                return

    async def _handle_http(self, scope, receive, send) -> None:
        router = self._router
        # 1. Buffer request body (enforcing size limit to prevent memory exhaustion)
        body = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunk = msg.get("body", b"")
            try:
                check_request_body_size(router, len(body) + len(chunk))
            except PayloadTooLarge:
                await self._send_response(
                    send,
                    scope["method"].upper(),
                    413,
                    [
                        (b"content-type", b"text/plain; charset=utf-8"),
                        (b"connection", b"close"),
                    ],
                    b"Request body too large",
                )
                return
            body.extend(chunk)
            if not msg.get("more_body", False):
                break

        try:
            status, headers, content = await self._prepare_response(scope, body)
        except SpiderwebNetworkException as exc:
            response = self._network_response(exc)
            status, headers, content = self._encode_response(
                response, response.render()
            )
        except SpiderwebException:
            raise
        except Exception:
            router.log.exception("Failed to prepare ASGI response")
            status = 500
            headers = [(b"content-type", b"text/plain; charset=utf-8")]
            content = b"Internal Server Error"

        await self._send_response(
            send, scope["method"].upper(), status, headers, content
        )

    @staticmethod
    async def _send_response(send, method, status, headers, content):
        if not permits_content_length(status):
            headers = [header for header in headers if header[0] != b"content-length"]
        if not permits_response_body(method, status):
            content = b""
        await send(
            {"type": "http.response.start", "status": status, "headers": headers}
        )
        await send({"type": "http.response.body", "body": content, "more_body": False})

    async def _prepare_response(self, scope, body):
        router = self._router
        environ = build_environ_from_asgi(scope, body)
        if not environ["CONTENT_LENGTH"]:
            raise BadRequest("Invalid Content-Length")
        length = _content_length(environ["CONTENT_LENGTH"])
        check_request_body_size(router, length)
        if length != len(body):
            raise BadRequest("Request body does not match Content-Length")
        try:
            request = router.get_request(environ)
        except ValueError as exc:
            raise BadRequest() from exc

        try:
            resp = await self._dispatch(request)
        except SpiderwebNetworkException as exc:
            if router.debug:
                router.log.error(traceback.format_exc())
                resp = debug_error_response(request, exc)
            else:
                resp = self._network_response(exc)
        except SpiderwebException:
            raise
        except Exception as exc:
            router.log.exception("ASGI request failed")
            if router.debug:
                resp = debug_error_response(request, exc)
            else:
                resp = await self._call_view(router.get_error_route(500), request, {})

        await router.process_response_middleware_async(request, resp)
        if isinstance(resp, TemplateResponse):
            resp.set_template_loader(router.template_loader)
            resp.set_string_loader(router.string_loader)
        rendered = await router.post_process_middleware_async(
            request, resp, resp.render()
        )
        result = self._encode_response(resp, rendered)
        if getattr(request, "_cache_pending", None) is not None:
            await asyncio.to_thread(router.store_cached_response, request, resp)
        return result

    async def _call_view(self, handler, request, url_kwargs):
        if inspect.iscoroutinefunction(handler):
            result = handler(request, **url_kwargs)
        else:
            result = await asyncio.to_thread(handler, request, **url_kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _dispatch(self, request) -> HttpResponse:
        router = self._router
        try:
            handler, url_kwargs, allowed_methods = router.get_route(request.path)
        except NotFound:
            handler = router.get_error_route(404)
            url_kwargs = {}
            allowed_methods = DEFAULT_ALLOWED_METHODS
        request.handler = handler

        # Host check first: an invalid host short-circuits before the method check
        # so we don't reveal route/method info to untrusted callers.
        if not router.check_valid_host(request):
            handler = router.get_error_route(403)
            url_kwargs = {}
        elif request.method not in allowed_methods:
            # RFC 7230: 405 takes priority when the path resolves but the method is wrong.
            handler = router.get_405_handler(allowed_methods)
            url_kwargs = {}

        abort = await router.process_request_middleware_async(request)
        if abort:
            return abort

        resp = await self._call_view(handler, request, url_kwargs)
        if resp is None:
            router.log.error(f"NoResponseError: view {handler!r} returned None")
            return HttpResponse(
                "View returned None",
                status_code=500,
                headers={"content-type": "text/plain; charset=utf-8"},
            )

        if not isinstance(resp, HttpResponse):
            router.log.error(
                f"Views must return an HttpResponse instance, got {type(resp).__name__}."
            )
            return await self._call_view(router.get_error_route(500), request, {})
        return resp

    def _network_response(self, exc: SpiderwebNetworkException) -> HttpResponse:
        status = (
            exc.code if isinstance(exc.code, int) and 100 <= exc.code <= 599 else 500
        )
        return HttpResponse(
            f"Something went wrong.\n\nCode: {exc.code}\n\nMsg: {exc.msg}\n\nDesc: {exc.desc}",
            status_code=status,
            headers={"content-type": "text/plain; charset=utf-8"},
        )

    def _encode_response(self, resp: HttpResponse, rendered):
        if isinstance(rendered, str):
            body_bytes = rendered.encode(DEFAULT_ENCODING)
        elif isinstance(rendered, list):
            body_bytes = b"".join(
                chunk.encode(DEFAULT_ENCODING) if isinstance(chunk, str) else chunk
                for chunk in rendered
            )
        else:
            body_bytes = rendered

        if not isinstance(body_bytes, bytes):
            raise TypeError("ASGI response body must render to bytes or text")
        normalised = {k.replace("_", "-"): v for k, v in resp.headers.items()}
        cookies = normalised.pop("set-cookie", [])
        varies = normalised.pop("vary", [])
        raw_headers = [
            (k.encode("latin1"), str(v).encode("latin1")) for k, v in normalised.items()
        ]
        for c in cookies:
            raw_headers.append((b"set-cookie", str(c).encode("latin1")))
        for v in varies:
            raw_headers.append((b"vary", str(v).encode("latin1")))

        return resp.status_code, raw_headers, body_bytes
