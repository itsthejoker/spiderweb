import asyncio
import hashlib
import inspect
import json
import math
import re
from functools import wraps

from spiderweb.cache_backends import (
    BaseCache,
    DatabaseCache,
    FileCache,
    InMemoryCache,
    MemcachedCache,
    RedisCache,
)
from spiderweb.exceptions import ConfigError
from spiderweb.response import (
    FileResponse,
    HttpResponse,
    JsonResponse,
    RedirectResponse,
    TemplateResponse,
)
from spiderweb.utils import Headers

__all__ = [
    "BaseCache",
    "CacheMixin",
    "DatabaseCache",
    "FileCache",
    "InMemoryCache",
    "MemcachedCache",
    "RedisCache",
]


def _has_private_directive(value):
    return any(
        item.strip().split("=", 1)[0].strip().lower()
        in {"private", "no-cache", "no-store"}
        for item in str(value or "").split(",")
    )


def _response_is_public(response):
    vary = response.headers.get("vary", [])
    if not isinstance(vary, (list, tuple)):
        vary = [vary]
    return (
        response.status_code == 200
        and not response.headers.get("set-cookie")
        and not _has_private_directive(response.headers.get("cache-control"))
        and not any(
            item.strip() == "*" for value in vary for item in str(value).split(",")
        )
    )


def _request_is_public(request):
    return (
        request.method in {"GET", "HEAD"}
        and not request.content
        and not request.environ.get("REMOTE_USER")
        and not request.environ.get("AUTH_TYPE")
        and not request.headers.get("cookie")
        and not request.headers.get("authorization")
        and not _has_private_directive(request.headers.get("cache-control"))
        and "no-cache" not in str(request.headers.get("pragma", "")).lower()
        and not request.SESSION
        and not getattr(getattr(request, "user", None), "is_authenticated", False)
    )


def _is_lossless_json(value):
    if value is None or type(value) in {str, int, bool}:
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_is_lossless_json(item) for item in value)
    if type(value) is dict:
        return all(
            type(key) is str and _is_lossless_json(item) for key, item in value.items()
        )
    return False


def _validate_record(record):
    if (
        not isinstance(record, dict)
        or type(record.get("status_code")) is not int
        or record["status_code"] != 200
        or record.get("kind") not in {"http", "json", "redirect", "template", "file"}
        or not isinstance(record.get("context"), dict)
        or not isinstance(record.get("headers"), dict)
        or not {"body", "data"} <= record.keys()
        or not _is_lossless_json(record)
    ):
        raise ValueError("Invalid cached response")
    if record["body"] is not None and not isinstance(record["body"], str):
        raise ValueError("Invalid cached response body")
    for name, value in record["headers"].items():
        if re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name.replace("_", "-")) is None:
            raise ValueError("Invalid cached header name")
        values = value if isinstance(value, list) else [value]
        if not values or any(
            not isinstance(item, str) or "\r" in item or "\n" in item for item in values
        ):
            raise ValueError("Invalid cached header value")
        for item in values:
            item.encode("latin1")
        if isinstance(value, list) and name.lower().replace("-", "_") not in {
            "set_cookie",
            "vary",
        }:
            raise ValueError("Invalid cached repeated header")
    if record["kind"] == "template":
        for name in ("template_path", "template_string"):
            value = record.get(name)
            if value is not None and (
                not isinstance(value, str)
                or (name == "template_path" and "\x00" in value)
            ):
                raise ValueError("Invalid cached template")
        if not (record.get("template_path") or record.get("template_string")):
            raise ValueError("Missing cached template")
    if record["kind"] == "file" and (
        not isinstance(record.get("filename"), str)
        or "\x00" in record["filename"]
        or not record["filename"]
    ):
        raise ValueError("Invalid cached filename")


def _serialize_response(response):
    response_type = type(response)
    supported = {
        HttpResponse: "http",
        JsonResponse: "json",
        RedirectResponse: "redirect",
        TemplateResponse: "template",
        FileResponse: "file",
    }
    if response_type not in supported or not _response_is_public(response):
        return None
    context = dict(response.context)
    if response_type is TemplateResponse:
        context.pop("request", None)
    record = {
        "kind": supported[response_type],
        "body": response.body,
        "data": response.data,
        "context": context,
        "status_code": response.status_code,
        "headers": dict(response.headers),
    }
    if response_type is TemplateResponse:
        record["template_path"] = (
            str(response.template_path) if response.template_path is not None else None
        )
        record["template_string"] = response.template_string
    if response_type is FileResponse:
        record["filename"] = str(response.filename)
    try:
        _validate_record(record)
        return json.dumps(record, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None


def _deserialize_response(payload, request):
    record = json.loads(payload)
    _validate_record(record)
    kwargs = {
        name: record[name]
        for name in ("body", "data", "context", "status_code", "headers")
    }
    kind = record["kind"]
    if kind == "template":
        response = TemplateResponse(
            request,
            template_path=record["template_path"],
            template_string=record["template_string"],
            **kwargs,
        )
    elif kind == "file":
        response = FileResponse(record["filename"], **kwargs)
    elif kind == "json":
        response = JsonResponse(**kwargs)
    elif kind == "redirect":
        response = RedirectResponse(record["headers"].get("location", "/"), **kwargs)
    elif kind == "http":
        response = HttpResponse(**kwargs)
    else:
        raise ValueError("Unknown cached response type")
    date = response.headers.get("date")
    response.headers = Headers()
    for name, value in record["headers"].items():
        response.headers[name] = value
    response.headers["date"] = date
    if not _response_is_public(response):
        raise ValueError("Cached response is not public")
    return response


class CacheMixin:
    cache_backend: BaseCache
    cache_ttl: float | None

    def init_cache(self, backend, ttl=None):
        if backend is not None and not isinstance(backend, BaseCache):
            raise ConfigError("cache must be a cache backend instance.")
        self.cache_backend = backend if backend is not None else InMemoryCache()
        self.cache_ttl = None if ttl is None else self.cache_backend.resolve_ttl(ttl)
        self.cache_backend.init_app(self)

    def cache(self, func=None, *, ttl=None, max_size=None):
        lifetime = self.cache_backend.resolve_ttl(
            self.cache_ttl if ttl is None else ttl
        )
        self.cache_backend.validate_max_size(max_size)

        def decorate(view):
            if not inspect.isfunction(view):
                raise ConfigError("@app.cache must decorate a view function.")

            if inspect.iscoroutinefunction(view):

                @wraps(view)
                async def async_cached(request, *args, **kwargs):
                    key, response = await asyncio.to_thread(
                        self._get_cached_response, request, view, args, kwargs, lifetime
                    )
                    if response is not None:
                        return response
                    response = await view(request, *args, **kwargs)
                    return self._prepare_cache_response(
                        request, response, key, lifetime, max_size
                    )

                return async_cached

            @wraps(view)
            def cached(request, *args, **kwargs):
                key, response = self._get_cached_response(
                    request, view, args, kwargs, lifetime
                )
                if response is not None:
                    return response
                response = view(request, *args, **kwargs)
                return self._prepare_cache_response(
                    request, response, key, lifetime, max_size
                )

            return cached

        return decorate if func is None else decorate(func)

    def _get_cached_response(self, request, view, args, kwargs, lifetime):
        if lifetime == 0 or not _request_is_public(request):
            return None, None
        parts = [
            view.__module__,
            view.__qualname__,
            request.method,
            request.environ.get("wsgi.url_scheme", "http"),
            request.headers.get("host"),
            request.path,
            request.environ.get("QUERY_STRING", ""),
            request.environ.get("SCRIPT_NAME", ""),
            request.environ.get("REMOTE_ADDR", ""),
            sorted(request.headers.items()),
            sorted(
                (name, value)
                for name, value in request.environ.items()
                if name.startswith("HTTP_")
            ),
            args,
            kwargs,
        ]
        key = None
        try:
            key = hashlib.sha256(
                json.dumps(parts, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()
            payload = self.cache_backend.get(key)
            if payload is not None:
                try:
                    return key, _deserialize_response(payload, request)
                except Exception:
                    self.cache_backend.delete(key)
                    raise
        except Exception:
            self.log.warning(
                "Cache lookup failed; running the view instead.", exc_info=True
            )
        return key, None

    def _prepare_cache_response(self, request, response, key, ttl, max_size):
        if key is None:
            return response
        if isinstance(response, dict):
            response = JsonResponse(data=response)
        if isinstance(response, HttpResponse) and _request_is_public(request):
            payload = _serialize_response(response)
            if payload is not None:
                request._cache_pending = (key, payload, ttl, max_size, response)
        return response

    def store_cached_response(self, request, response):
        pending = getattr(request, "_cache_pending", None)
        if pending is None:
            return
        del request._cache_pending
        key, payload, ttl, max_size, original = pending
        if (
            response is not original
            or not _request_is_public(request)
            or not _response_is_public(response)
        ):
            return
        try:
            self.cache_backend.set(key, payload, ttl=ttl, max_size=max_size)
        except Exception:
            self.log.warning(
                "Cache storage failed; serving the response without caching.",
                exc_info=True,
            )
