import re
from wsgiref.util import setup_testing_defaults

import pytest

from spiderweb.exceptions import ConfigError
from spiderweb.response import HttpResponse
from spiderweb.tests.helpers import StartResponse, setup


@pytest.fixture(params=["wsgi", "asgi"])
def host_client(request):
    async def send(
        host,
        *,
        allowed_hosts=("trusted.example",),
        method="GET",
        path="/",
        extra_headers=(),
        expected_allow=None,
    ):
        app, _, _ = setup(allowed_hosts=allowed_hosts, db="sqlite://")
        calls = []

        @app.route("/", allowed_methods=["GET"])
        def view(request):
            calls.append(request.method)
            return HttpResponse("accepted")

        @app.route("/items/<int:item_id>", allowed_methods=["POST"])
        def item(request, item_id):
            calls.append(request.method)
            assert item_id == 42
            return HttpResponse("accepted")

        headers = [] if host is None else [(b"host", host.encode("latin1"))]
        headers.extend(extra_headers)
        try:
            if request.param == "wsgi":
                environ = {}
                setup_testing_defaults(environ)
                environ.pop("HTTP_HOST", None)
                environ.update(REQUEST_METHOD=method, PATH_INFO=path)
                for name, value in headers:
                    key = f"HTTP_{name.decode('latin1').upper().replace('-', '_')}"
                    decoded = value.decode("latin1")
                    if key in environ:
                        environ[key] += f", {decoded}"
                    else:
                        environ[key] = decoded
                start_response = StartResponse()
                body = b"".join(app(environ, start_response))
                status = int(start_response.status.split()[0])
                allow = start_response.get_headers().get("allow")
            else:
                messages = []
                scope = {
                    "type": "http",
                    "http_version": "1.1",
                    "scheme": "http",
                    "method": method,
                    "path": path,
                    "query_string": b"",
                    "server": ("trusted.example", 80),
                    "headers": headers,
                }

                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def send_message(message):
                    messages.append(message)

                await app.asgi_app(scope, receive, send_message)
                assert messages[0]["type"] == "http.response.start"
                status = messages[0]["status"]
                allow = dict(messages[0]["headers"]).get(b"allow")
                if allow is not None:
                    allow = allow.decode("latin1")
                body = b"".join(message.get("body", b"") for message in messages[1:])
            assert allow == expected_allow
            assert calls == ([method] if status == 200 else [])
            if status == 200:
                assert body == b"accepted"
            return status
        finally:
            app.db_engine.dispose()

    return send


@pytest.mark.parametrize(
    "host",
    ["trusted.example.attacker.invalid", "trusted.example:443.attacker.invalid"],
)
@pytest.mark.asyncio
async def test_hostile_suffix_is_rejected(host_client, host):
    assert await host_client(host) == 403


@pytest.mark.parametrize(
    ("rule", "host", "accepted"),
    [
        ("trusted.example", "trusted.example", True),
        ("trusted.example", "TRUSTED.EXAMPLE", True),
        ("TRUSTED.EXAMPLE", "trusted.example", True),
        ("trusted.example", "trusted.example:443", True),
        ("trusted.example", "trusted.example:8000", True),
        ("trusted.example", "untrusted.example", False),
        ("trusted.example", "trustedXexample", False),
        ("trusted.example", "sub.trusted.example", False),
        ("trusted.example:443", "trusted.example:443", True),
        ("trusted.example:00443", "TRUSTED.EXAMPLE:0443", True),
        ("trusted.example:443", "trusted.example", False),
        ("trusted.example:443", "trusted.example:80", False),
        ("trusted.example:443", "trusted.example:4430", False),
        ("*.trusted.example", "sub.trusted.example", True),
        ("*.trusted.example", "deep.sub.trusted.example:8000", True),
        ("*.TRUSTED.EXAMPLE", "SUB.trusted.example", True),
        ("*.trusted.example", "trusted.example", False),
        ("*.trusted.example", "nottrusted.example", False),
        ("*.trusted.example", "sub.trusted.example.attacker.invalid", False),
        ("*.trusted.example:8000", "sub.trusted.example:8000", True),
        ("*.trusted.example:8000", "sub.trusted.example:80", False),
        ("*.trusted.example:8000", "sub.trusted.example", False),
        ("localhost", "LOCALHOST:8000", True),
        ("127.0.0.1", "127.0.0.1:8000", True),
        ("127.0.0.1", "127.0.0.10", False),
        ("[::1]", "[::1]", True),
        ("[::1]", "[::1]:8000", True),
        ("[2001:db8::1]", "[2001:0DB8:0:0:0:0:0:1]:8000", True),
        ("[2001:0DB8:0:0:0:0:0:1]", "[2001:db8::1]", True),
        ("[::1]:8000", "[::1]:8000", True),
        ("[::1]:8000", "[::1]:80", False),
        ("[::1]", "[::2]", False),
        ("*", "elsewhere.invalid:65535", True),
        ("*", "xn--bcher-kva.example:0", True),
        ("*", "[::ffff:192.0.2.1]", True),
        (re.compile(r"trusted\.example"), "trusted.example", True),
        (re.compile(r"trusted\.example"), "trusted.example.attacker.invalid", False),
        (re.compile(r"trusted\.example"), "trusted.example:8000", False),
        (re.compile(r"trusted\.example(?::[0-9]+)?"), "TRUSTED.EXAMPLE:8000", True),
        (re.compile(r"(?:trusted|other)\.example"), "other.example", True),
        (re.compile(r"TRUSTED\.EXAMPLE", re.IGNORECASE), "trusted.example", True),
    ],
)
@pytest.mark.asyncio
async def test_allowed_host_rules(host_client, rule, host, accepted):
    assert await host_client(host, allowed_hosts=[rule]) == (200 if accepted else 403)


@pytest.mark.parametrize(
    "allowed_hosts", [["trusted.example"], ["*"], [re.compile(".*")]]
)
@pytest.mark.parametrize(
    "host",
    [
        None,
        "",
        " trusted.example",
        "trusted.example ",
        "trusted.example\t",
        "trusted.example\r\n",
        "trusted.example\x00",
        "trusted.example\x7f",
        "trusted.example/",
        "trusted.example/path",
        "trusted.example?query",
        "trusted.example#fragment",
        "trusted.example@attacker.invalid",
        "user@trusted.example",
        "trusted.example\\attacker.invalid",
        "trusted.example%2eattacker.invalid",
        "https://trusted.example",
        "trusted.example,attacker.invalid",
        "trusted.example, trusted.example",
        "trusted.example:",
        "trusted.example:abc",
        "trusted.example:-1",
        "trusted.example:+80",
        "trusted.example:65536",
        "trusted.example:80:90",
        "trusted.example:999999999999999999999999",
        "trusted.example:²80",
        "trusted.example.",
        ".trusted.example",
        "a..trusted.example",
        "-sub.trusted.example",
        "sub-.trusted.example",
        "sub_domain.trusted.example",
        "*.trusted.example",
        "bücher.example",
        f"{'a' * 64}.example",
        ".".join(["a" * 63] * 4),
        "::1",
        "[::1",
        "[::1]suffix",
        "[::1]:",
        "[::1]:65536",
        "[::gg]",
        "[127.0.0.1]",
        "[fe80::1%eth0]",
    ],
)
@pytest.mark.asyncio
async def test_invalid_host_is_rejected_even_with_permissive_rules(
    host_client, allowed_hosts, host
):
    assert await host_client(host, allowed_hosts=allowed_hosts) == 403


@pytest.mark.parametrize("allowed_hosts", [None, ["*"]])
@pytest.mark.asyncio
async def test_default_allows_valid_hosts(host_client, allowed_hosts):
    assert (
        await host_client("anywhere.example:8000", allowed_hosts=allowed_hosts) == 200
    )


@pytest.mark.asyncio
async def test_empty_allowlist_rejects_all(host_client):
    assert await host_client("trusted.example", allowed_hosts=[]) == 403


@pytest.mark.asyncio
async def test_multiple_rules(host_client):
    assert (
        await host_client(
            "trusted.example", allowed_hosts=["other.example", "trusted.example"]
        )
        == 200
    )


@pytest.mark.parametrize("host", [None, "attacker.invalid"])
@pytest.mark.asyncio
async def test_forwarded_headers_cannot_supply_a_trusted_host(host_client, host):
    assert (
        await host_client(
            host,
            extra_headers=[
                (b"x-forwarded-host", b"trusted.example"),
                (b"forwarded", b"host=trusted.example"),
                (b"http-host", b"trusted.example"),
            ],
        )
        == 403
    )


@pytest.mark.asyncio
async def test_repeated_host_headers_are_rejected(host_client):
    assert (
        await host_client(
            "trusted.example",
            allowed_hosts=["*"],
            extra_headers=[(b"host", b"trusted.example")],
        )
        == 403
    )


@pytest.mark.parametrize(
    "host,method,status,allow",
    [
        ("trusted.example", "GET", 405, "POST"),
        ("attacker.invalid", "GET", 403, None),
        ("attacker.invalid", "POST", 403, None),
        ("trusted.example", "POST", 200, None),
    ],
)
@pytest.mark.asyncio
async def test_parameterized_route_dispatch(host_client, host, method, status, allow):
    result = await host_client(
        host, path="/items/42", method=method, expected_allow=allow
    )
    assert result == status


@pytest.mark.parametrize(("path", "method"), [("/", "POST"), ("/missing", "GET")])
@pytest.mark.asyncio
async def test_invalid_host_precedes_method_and_route_errors(host_client, path, method):
    assert await host_client("attacker.invalid", path=path, method=method) == 403


@pytest.mark.parametrize(
    "allowed_hosts",
    [
        "trusted.example",
        b"trusted.example",
        [None],
        [123],
        [re.compile(b"trusted\\.example")],
        [""],
        ["https://trusted.example"],
        ["trusted.example/path"],
        ["trusted.example:abc"],
        ["trusted.example:65536"],
        ["trusted.example."],
        ["trusted.example|attacker.invalid"],
        ["trusted.example$"],
        ["trusted.example*"],
        ["**.trusted.example"],
        ["sub.*.trusted.example"],
        ["*:8000"],
        ["*.127.0.0.1"],
        ["*.[::1]"],
    ],
)
def test_invalid_host_configuration(allowed_hosts):
    with pytest.raises(ConfigError, match="allowed_hosts"):
        setup(allowed_hosts=allowed_hosts, db="sqlite://")
