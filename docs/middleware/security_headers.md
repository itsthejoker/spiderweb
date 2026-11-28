---
icon: shield
nav:
  badge: NEW|info
---

# security headers middleware

[!badge New in 2.8.0!]

```python
from spiderweb import SpiderwebRouter

app = SpiderwebRouter(
    middleware=["spiderweb.middleware.security_headers.SecurityHeadersMiddleware"],
)
```

Most production apps should send a baseline set of security headers on every response. `SecurityHeadersMiddleware` does that for you: it sets each configured header on the response in `process_response`, without overriding any header your view already set. It has no ordering requirements and works the same in WSGI and ASGI mode.

The headers sent by default:

| Header | Default value |
|--------|---------------|
| `X-Content-Type-Options` | `nosniff` (always sent) |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `strict-origin-when-cross-origin` |

`Content-Security-Policy` and `Strict-Transport-Security` are not sent unless you configure them, since there is no safe universal default for either.

## x_frame_options

Defaults to `"DENY"`. Valid values are `"DENY"` and `"SAMEORIGIN"`; pass `None` to disable the header. An invalid value raises a `ConfigError` at startup.

```python
app = SpiderwebRouter(
    middleware=["spiderweb.middleware.security_headers.SecurityHeadersMiddleware"],
    x_frame_options="SAMEORIGIN",
)
```

## referrer_policy

Defaults to `"strict-origin-when-cross-origin"`. Valid values are `no-referrer`, `no-referrer-when-downgrade`, `origin`, `origin-when-cross-origin`, `same-origin`, `strict-origin`, `strict-origin-when-cross-origin`, and `unsafe-url`; pass `None` to disable the header. An invalid value raises a `ConfigError` at startup.

```python
app = SpiderwebRouter(
    middleware=["spiderweb.middleware.security_headers.SecurityHeadersMiddleware"],
    referrer_policy="no-referrer",
)
```

## content_security_policy

Defaults to `None` (header not sent). Set it to your CSP string:

```python
app = SpiderwebRouter(
    middleware=["spiderweb.middleware.security_headers.SecurityHeadersMiddleware"],
    content_security_policy="default-src 'self'; img-src 'self' https:",
)
```

## strict_transport_security

Defaults to `None` (header not sent). Only enable this when serving over HTTPS -- the built-in dev server is plain HTTP, so sending HSTS there is not useful:

```python
app = SpiderwebRouter(
    middleware=["spiderweb.middleware.security_headers.SecurityHeadersMiddleware"],
    strict_transport_security="max-age=31536000; includeSubDomains",
)
```

> [!NOTE]
> Headers set directly by a view always win over the middleware defaults. For example, a view returning `HttpResponse(..., headers={"X-Frame-Options": "SAMEORIGIN"})` keeps its own value.
