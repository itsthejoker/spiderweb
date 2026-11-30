import html
import os
import traceback

from spiderweb.response import TemplateResponse
from spiderweb.utils import get_http_status_by_code


def debug_error_response(request, exc: BaseException) -> TemplateResponse:
    """Plain error page with the traceback. Only ever rendered when debug=True.

    Uses the exception's own HTTP code when it has one (e.g. NotFound -> 404),
    falling back to 500.
    """
    code = getattr(exc, "code", None)
    if not isinstance(code, int):
        code = 500
    try:
        status_line = get_http_status_by_code(code) or "500 Internal Server Error"
    except ValueError:
        code = 500
        status_line = "500 Internal Server Error"
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))

    env_vars = sorted(os.environ.items())
    env_vars = [
        (
            k,
            (
                v
                if not any(
                    [
                        k.endswith("_SECRET"),
                        k.endswith("_TOKEN"),
                        k.endswith("_KEY"),
                        k.endswith("_PASS"),
                    ]
                )
                else ("*" * (len(str(v)) - 3) + v[:3])
            ),
        )
        for k, v in env_vars
    ]

    routes = []
    server = getattr(request, "server", None)
    for pattern, route in (getattr(server, "_routes", None) or {}).items():
        func = route.get("func")
        routes.append(
            {
                "path": route.get("reverse") or pattern.pattern,
                "methods": ", ".join(
                    m.upper() for m in route.get("allowed_methods") or []
                ),
                "name": route.get("name") or "",
                "view": getattr(func, "__name__", type(func).__name__),
            }
        )
    routes.sort(key=lambda r: r["path"])

    context = {
        "title": html.escape(status_line),
        "traceback": tb,
        "status_code": code,
        "error_type": type(exc).__name__,
        "error_message": str(exc),
        "env_vars": env_vars,
        "routes": routes,
    }

    return TemplateResponse(
        request, "_internal/debug.html", context=context, status_code=code
    )
