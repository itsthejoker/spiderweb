import html
import traceback

from spiderweb.response import HttpResponse
from spiderweb.utils import get_http_status_by_code


def debug_error_response(request, exc: BaseException) -> HttpResponse:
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
    page = (
        "<!DOCTYPE html>\n"
        "<html>\n"
        f'<head><meta charset="utf-8"><title>{html.escape(status_line)}</title></head>\n'
        "<body>\n"
        f"<h1>{html.escape(status_line)}</h1>\n"
        f"<p><code>{html.escape(type(exc).__name__)}</code>:"
        f" {html.escape(str(exc))}</p>\n"
        f"<p>{html.escape(request.method)} {html.escape(request.path)}</p>\n"
        f"<pre>{html.escape(tb)}</pre>\n"
        "</body>\n"
        "</html>\n"
    )
    return HttpResponse(page, status_code=code)
