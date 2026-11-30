import datetime
import json
import mimetypes
import re
import urllib.parse
from os import PathLike
from typing import Any
from wsgiref.util import FileWrapper

from multipart import MultiDict

from spiderweb.constants import REGEX_COOKIE_NAME
from spiderweb.exceptions import GeneralException
from spiderweb.request import Request
from spiderweb.utils import Headers

mimetypes.init()


class HttpResponse:
    def __init__(
        self,
        body: str | None = None,
        data: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        status_code: int = 200,
        headers: dict[str, Any] | None = None,
    ):
        self.body = body
        self.data = data
        self.context = context if context else {}
        self.status_code = status_code
        self._headers = headers if headers else {}
        self.headers = Headers()
        for k, v in self._headers.items():
            self.headers[k.lower()] = v
        if not self.headers.get("content-type"):
            self.headers["content-type"] = "text/html; charset=utf-8"
        self.headers["server"] = "Spiderweb"
        self.headers["date"] = datetime.datetime.now(tz=datetime.UTC).strftime(
            "%a, %d %b %Y %H:%M:%S GMT"
        )

    def __str__(self):
        return self.body

    def set_cookie(
        self,
        name: str,
        value: str,
        domain: str | None = None,
        expires: datetime.datetime | None = None,
        http_only: bool | None = None,
        max_age: int | None = None,
        partitioned: bool | None = None,
        path: str | None = None,
        secure: bool = False,
        same_site: str | None = None,
    ):
        if not bool(re.match(REGEX_COOKIE_NAME, name)):
            url = "https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Set-Cookie#attributes"
            raise GeneralException(
                f"Cookie name has illegal characters. See {url} for information on"
                f" allowed characters."
            )
        additions = {}
        booleans = []

        if domain:
            additions["Domain"] = domain
        if expires:
            additions["Expires"] = expires.strftime("%a, %d %b %Y %H:%M:%S GMT")
        if max_age:
            additions["Max-Age"] = int(max_age)
        if path:
            additions["Path"] = path
        if same_site:
            valid_values = ["strict", "lax", "none"]
            if same_site.lower() not in valid_values:
                raise GeneralException(
                    f"Invalid value {same_site} for `same_site` cookie attribute. Valid"
                    f" options are 'strict', 'lax', or 'none'."
                )
            additions["SameSite"] = same_site.title()

        if http_only:
            booleans.append("HttpOnly")
        if partitioned:
            booleans.append("Partitioned")
        if secure:
            booleans.append("Secure")

        attrs = [f"{k}={v}" for k, v in additions.items()]
        attrs += booleans
        attrs = [urllib.parse.quote_plus(value)] + attrs
        cookie = f"{name}={'; '.join(attrs)}"

        if "set-cookie" in self.headers:
            self.headers["set-cookie"].append(cookie)
        else:
            self.headers["set-cookie"] = [cookie]

    def render(self) -> str:
        return str(self.body)


class FileResponse(HttpResponse):
    def __init__(self, filename, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.filename = filename
        self.content_type = mimetypes.guess_type(self.filename)[0]
        self.headers["content-type"] = self.content_type

    def render(self) -> list[bytes]:
        with open(self.filename, "rb") as f:
            self.body = [chunk for chunk in FileWrapper(f)]
        return self.body


class JsonResponse(HttpResponse):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.headers["content-type"] = "application/json"

    def render(self) -> str:
        if isinstance(self.data, MultiDict):
            self.data = self.data.dict
        return json.dumps(self.data)


class RedirectResponse(HttpResponse):
    def __init__(self, location: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.status_code = 302
        self.headers["location"] = location


class TemplateResponse(HttpResponse):
    def __init__(
        self,
        request: Request,
        template_path: PathLike | str | None = None,
        template_string: str | None = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.context["request"] = request
        self.template_path = template_path
        self.template_string = template_string
        self.template_loader = None
        self.string_loader = None
        self._template = None
        if not template_path and not template_string:
            raise GeneralException("TemplateResponse requires a template.")

    def render(self) -> str:
        if self.template_path:
            if self.template_loader is None:
                raise GeneralException(
                    "TemplateResponse has no loader. Render it through the server"
                    " or call set_template_loader() first."
                )
            self._template = self.template_loader.get_template(self.template_path)
        else:
            self._template = self.string_loader.from_string(self.template_string)

        return self._template.render(**self.context)

    def set_template_loader(self, loader):
        self.template_loader = loader

    def set_string_loader(self, loader):
        self.string_loader = loader
