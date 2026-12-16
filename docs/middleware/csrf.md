---
icon: key
---

# csrf middleware

```python
from spiderweb import SpiderwebRouter

app = SpiderwebRouter(
    middleware=[
            "spiderweb.middleware.sessions.SessionMiddleware",
            "spiderweb.middleware.csrf.CSRFMiddleware",
        ],
)
```

Cross-site request forgery, put simply, is a method for attackers to make legitimate-looking requests in your name to a service or system that you've previously authenticated to. Ways that we can protect against this involve aggressively expiring session cookies, special IDs for forms that are keyed to a specific user, and more.

> [!TIP]
> Notice that in the example above, SessionMiddleware is also included in the middleware list. The CSRF middleware requires the SessionMiddleware to function, and SessionMiddleware must be placed above it in the middleware list.

## Sharing a key across workers

Before deploying, give every worker for your app the same session database and
**one persistent Fernet key**. Otherwise a form served by one worker can fail
when another worker handles the submission, or after you restart the server.

Generate a key once in a private Python session:

```python
from cryptography.fernet import Fernet

key = Fernet.generate_key().decode("ascii")
```

Store the value of `key` in your deployment's secret manager and supply it as
`SPIDERWEB_SECRET_KEY` to every worker. Don't commit it, log it, or generate a
new one at startup. Use a separate key for each app and environment.

Spiderweb reads `SPIDERWEB_SECRET_KEY` when you create the router. Passing
`secret_key` directly as a string or bytes takes precedence. To make a missing
variable stop startup instead of falling back to a temporary key, use
`secret_key=os.environ["SPIDERWEB_SECRET_KEY"]` after importing `os`.
An empty or invalid key raises `ConfigError`.

If you omit both settings, Spiderweb generates a temporary key for local use
and logs a warning when CSRF middleware is enabled. Changing keys invalidates
outstanding tokens. Update all workers together and reload any open forms.

## Which requests need a token?

`GET`, `HEAD`, `OPTIONS`, and `TRACE` skip CSRF checks. Every other method,
including `POST`, `PUT`, `PATCH`, `DELETE`, and custom methods, needs a valid
CSRF token tied to the existing session. This includes same-origin requests and
requests from `csrf_trusted_origins`. Trusting an origin never replaces the token.

Send the token in the `X-CSRF-Token` header, keeping the session cookie from the
response that supplied it. Spiderweb includes that header in responses, so you
can get a token with a safe request before submitting data. You can also send the
token as a `csrf_token` form field on `POST`. Requests also need to pass the
[origin checks below](#trusted-origins), unless the view is explicitly CSRF-exempt.

## CSRF and Forms

When you create a form, submitting data to the form is the part where things can go wrong. The CSRF middleware grants you two extra pieces in the TemplateResponse response: `csrf_token` and `csrf_token_raw`. `csrf_token` is a preformatted HTML input with preset attributes, ready for use, that you can drop into your template, while `csrf_token_raw` is the token itself with no extra formatting in case you'd like to do something else with it.

Here's an example app that renders a form with two input fields and a checkbox, accepts the form data, and sends back the information as JSON.

```python
# myapp.py
from spiderweb import SpiderwebRouter
from spiderweb.response import JsonResponse, TemplateResponse

app = SpiderwebRouter(
    templates_dirs=["templates"],
    middleware=[
            "spiderweb.middleware.sessions.SessionMiddleware",
            "spiderweb.middleware.csrf.CSRFMiddleware",
        ],
)

@app.route("/", allowed_methods=["GET", "POST"])
def form(request):
    if request.method == "POST":
        return JsonResponse(data=request.POST)
    else:
        return TemplateResponse(request, "form.html")
```

```html
<!-- templates/form.html -->
<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Form Demo</title>
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet"
          integrity="sha384-QWTKZyjpPEjISv5WaRU9OFeRpok6YctnYmDr5pNlyT2bRjXh0JMhjY6hW+ALEwIH" crossorigin="anonymous">
</head>
<body>
<div class="container">
    <h1>Example Form</h1>
    <form action="" method="post">
    <div class="mb-3">
        <input type="email" class="form-control" name="email" id="emailInput" placeholder="name@example.com">
    </div>
    <div class="mb-3">
        <label for="exampleFormControlTextarea1" class="form-label">Example textarea</label>
        <textarea class="form-control" name="comment" id="exampleFormControlTextarea1" rows="3"></textarea>
    </div>
    <div class="mb-3 form-check">
        <input type="checkbox" name="formcheck" class="form-check-input" id="exampleCheck1">
        <label class="form-check-label" for="exampleCheck1">Check me out</label>
    </div>
    {{ csrf_token }}

    <button type="submit" class="btn btn-primary">Submit</button>
</form>
</div>
<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"
        integrity="sha384-YvpcrYf0tY3lHB60NNkmXc5s9fDVZLESaAA55NDzOxhy9GkcIdslK1eN7N6jIeHz"
        crossorigin="anonymous"></script>
</body>
</html>
```

With this complete app, it will serve and accept the form. Note towards the bottom of `form.html` the line `{{ csrf_token }}` -- this is the inserted key. Include it inside your form so the submission carries the session's token. The request must also pass the origin checks below.

## Trusted origins

`csrf_trusted_origins` defaults to an empty list. Configure complete HTTP or HTTPS
origins, including the scheme and any non-default port:

```python
app = SpiderwebRouter(
    middleware=[
        "spiderweb.middleware.sessions.SessionMiddleware",
        "spiderweb.middleware.csrf.CSRFMiddleware",
    ],
    csrf_trusted_origins=[
        "https://forms.example.com",
        "https://*.partners.example.com",
        "http://localhost:8000",
    ],
)
```

> [!WARNING]
> This setting allows cross-origin sources, not token-free requests. Every unsafe
> request still needs a valid session-bound token. Only list origins you control
> and trust to submit requests using your users' sessions. A wildcard grants this
> trust to every matching subdomain, including nested subdomains. Do not use it for
> domains with untrusted tenants or content. This is not authentication,
> authorization, or a CORS configuration.

For methods other than `GET`, `HEAD`, `OPTIONS`, and `TRACE`, Spiderweb checks
where the request came from as well as its token:

- If `Origin` is present, it must be a well-formed, complete HTTP(S) origin that
  matches either the current request's scheme and validated `Host`, or an entry
  in `csrf_trusted_origins`. An untrusted, malformed, empty, or `null` origin is
  rejected even when the token is valid.
- If `Origin` is absent on an HTTPS request, a valid HTTPS `Referer` is required.
  Its origin must match the current request's origin or a configured trusted
  origin. A normal URL with a path, query string, or fragment is fine here.
  Missing, malformed, insecure, or untrusted referers are rejected.
- If `Origin` is absent on an HTTP request, only the token is required.

`Origin` takes precedence over `Referer`, so a good referer cannot rescue a bad
origin. The misspelled `Referrer` header is ignored.

Your own origin does not need an entry in `csrf_trusted_origins`. `allowed_hosts`
controls which destinations your app serves, not which sources it trusts.
Requests from another allowed hostname are still cross-origin and need an entry
in `csrf_trusted_origins` as well as a valid token.

Behind a reverse proxy, configure your trusted WSGI or ASGI server to provide the
correct request scheme. Spiderweb uses that scheme and the validated `Host` for
its own origin, not arbitrary `Forwarded` or `X-Forwarded-*` headers. Unconfigured
forwarded headers cannot establish trust or bypass the HTTPS referer check.

Matching compares the complete scheme, hostname, and effective port. Scheme and
hostname comparisons are case-insensitive. Omitted ports mean 80 for HTTP and 443
for HTTPS, so `https://forms.example.com:443` matches
`https://forms.example.com`, but HTTP and other ports do not. IPv4 addresses and
bracketed IPv6 addresses are supported. Use ASCII hostnames (Punycode for
internationalized domain names).

Only a leading `*.` hostname wildcard is supported. For example,
`https://*.partners.example.com` matches `https://one.partners.example.com` and
`https://one.two.partners.example.com`, but not `https://partners.example.com` or
`https://one.partners.example.com.attacker.invalid`. Add the base domain
separately if it should also be trusted. Wildcards are not supported for IP
addresses.

Origins cannot contain credentials, paths (including a trailing slash), query
strings, fragments, whitespace, percent escapes, or trailing hostname dots.
Malformed configuration fails middleware startup checks. These restrictions apply
to origin strings, not the path, query string, or fragment of a `Referer` URL.

### Updating existing configuration

If you're upgrading from the trusted-origin token exemption, update your clients
too:

- Send a valid session-bound token for every unsafe method, not just `POST`.
  Same-origin and trusted-origin requests no longer skip token validation.
- A valid token no longer makes an untrusted or malformed `Origin` acceptable.
  Add legitimate cross-origin sources to `csrf_trusted_origins`, not just
  `allowed_hosts` or the CORS allowlist.
- HTTPS requests without `Origin` now need a valid HTTPS `Referer` from your own
  or a trusted origin. Check your clients' referrer policies and your reverse
  proxy's request scheme configuration. HTTP requests without `Origin` still
  need only a token.

Origin normalization and wildcard matching are unchanged. Bare hostnames and compiled regular expressions are no longer accepted. Replace
an entry such as `forms.example.com` with `https://forms.example.com`, selecting
the actual scheme and port used by your application. Replace broad wildcard or
regex rules with explicit origins or the leading `*.` form above. A list or tuple
of origin strings is accepted; a single string is not. This change does not alter
`allowed_hosts` or the CORS allowlist.

## Marking views as CSRF-Exempt

```python
from spiderweb.decorators import csrf_exempt
```

If you deliberately want an endpoint to skip CSRF verification, Spiderweb provides a decorator for this use case:

```python
@csrf_exempt
@app.route("/form", allowed_methods=["GET", "POST"])
def form(request):
    ...
```

Just drop it above the route information for your function and Spiderweb will skip both origin and token checks for that view, including on unsafe methods. Only do this when the endpoint has another appropriate way to protect against forged requests.
