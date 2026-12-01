import re

import pytest

from spiderweb import SpiderwebRouter, StartupErrors
from spiderweb.tests.helpers import RequestFactory


@pytest.fixture
def csrf_app(tmp_path):
    app = SpiderwebRouter(
        db=str(tmp_path / "csrf.db"),
        middleware=[
            "spiderweb.middleware.sessions.SessionMiddleware",
            "spiderweb.middleware.csrf.CSRFMiddleware",
        ],
        csrf_trusted_origins=[
            "https://trusted.example",
            "https://*.partners.example",
            "http://localhost:8000",
            "https://[::1]:8443",
        ],
    )
    yield app
    app.db_engine.dispose()


@pytest.mark.parametrize(
    "origin",
    [
        "https://trusted.example.attacker.invalid",
        "https://trusted.example:443.attacker.invalid",
        "https://trusted.example@attacker.invalid",
        "https://attacker.invalid@trusted.example",
        "https://trusted.example\\@attacker.invalid",
        "https://trusted.example/attacker.invalid",
        "https://trusted.example/",
        "https://trusted.example?",
        "https://trusted.example#",
        "https://trusted.example:444",
        "http://trusted.example",
        "https://trusted.example:",
        "https://trusted.example:invalid",
        "https://trusted.example:65536",
        "https://trusted.example:-1",
        "https://trusted.example%2eattacker.invalid",
        "https://trusted.example\n.attacker.invalid",
        "https://trusted.example\t",
        " https://trusted.example",
        "https://trusted.example\x00",
        "https://trusted.example https://attacker.invalid",
        "https://trusted.example,https://attacker.invalid",
        "https://trusted.example.",
        "https://trusted..example",
        "https://-trusted.example",
        "https://trusted_.example",
        "https://*.partners.example",
        "https://partners.example",
        "https://notpartners.example",
        "https://one.partners.example.attacker.invalid",
        "https://one.partners.example:444",
        "http://one.partners.example",
        "http://localhost",
        "https://localhost:8000",
        "https://[::1]:8443.attacker.invalid",
        "https://[::1]attacker.invalid:8443",
        "https://[::1%25lo]:8443",
        "https://[::2]:8443",
        "https://[::1]",
        "https://[invalid]:8443",
        "https://",
        "//trusted.example",
        "trusted.example",
        "null",
        "",
    ],
)
def test_untrusted_origins_do_not_match(csrf_app, origin):
    request = RequestFactory.create_request(headers={"HTTP_ORIGIN": origin})

    assert csrf_app.middleware[1].is_trusted_origin(request) is False


@pytest.mark.parametrize(
    "origin",
    [
        "https://trusted.example",
        "https://trusted.example:443",
        "HTTPS://TRUSTED.EXAMPLE",
        "https://one.partners.example",
        "https://one.two.partners.example:443",
        "http://localhost:8000",
        "https://[::1]:8443",
        "https://[0:0:0:0:0:0:0:1]:8443",
    ],
)
def test_complete_trusted_origins_match(csrf_app, origin):
    request = RequestFactory.create_request(headers={"HTTP_ORIGIN": origin})

    assert csrf_app.middleware[1].is_trusted_origin(request) is True


@pytest.mark.parametrize("origin", [None, "", "null", "https://attacker.invalid"])
def test_host_and_referer_cannot_substitute_for_origin(csrf_app, origin):
    headers = {
        "HTTP_HOST": "https://trusted.example",
        "HTTP_REFERER": "https://trusted.example",
        "HTTP_REFERRER": "https://trusted.example",
    }
    if origin is not None:
        headers["HTTP_ORIGIN"] = origin
    request = RequestFactory.create_request(headers=headers)

    assert csrf_app.middleware[1].is_trusted_origin(request) is False


@pytest.mark.parametrize(
    "origins",
    [
        "https://trusted.example",
        False,
        42,
        [None],
        [42],
        [re.compile(r"https://trusted\.example")],
        ["trusted.example"],
        ["https://trusted.example/"],
        ["https://trusted.example?"],
        ["https://trusted.example#"],
        ["https://user@trusted.example"],
        ["https://trusted.example:bad"],
        ["https://trusted.example:65536"],
        ["https://trusted.example:"],
        ["https://trusted.example\n"],
        ["https://[::1]suffix"],
        ["https://[invalid]"],
        ["https://*.127.0.0.1"],
        ["https://*"],
        ["https://trusted.*.example"],
        ["https://*trusted.example"],
        ["https://trusted..example"],
        ["https://-trusted.example"],
        ["https://trusted_.example"],
        ["null"],
        ["file://trusted.example"],
    ],
)
def test_invalid_trusted_origin_configuration_fails_startup(tmp_path, origins):
    with pytest.raises(StartupErrors):
        SpiderwebRouter(
            db=str(tmp_path / "csrf.db"),
            middleware=[
                "spiderweb.middleware.sessions.SessionMiddleware",
                "spiderweb.middleware.csrf.CSRFMiddleware",
            ],
            csrf_trusted_origins=origins,
        )


@pytest.mark.parametrize(
    ("configured", "origin"),
    [
        (("HTTPS://TRUSTED.EXAMPLE:443",), "https://trusted.example"),
        (["http://trusted.example:80"], "http://trusted.example"),
        (["https://127.0.0.1"], "https://127.0.0.1:443"),
        (["https://[0:0:0:0:0:0:0:1]"], "https://[::1]:443"),
    ],
)
def test_configured_origins_are_normalized(tmp_path, configured, origin):
    app = SpiderwebRouter(
        db=str(tmp_path / "csrf.db"),
        middleware=[
            "spiderweb.middleware.sessions.SessionMiddleware",
            "spiderweb.middleware.csrf.CSRFMiddleware",
        ],
        csrf_trusted_origins=configured,
    )
    request = RequestFactory.create_request(headers={"HTTP_ORIGIN": origin})

    assert app.middleware[1].is_trusted_origin(request) is True
    app.db_engine.dispose()
