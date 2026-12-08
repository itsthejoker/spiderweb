import re
from collections.abc import Sequence
from ipaddress import IPv6Address, ip_address

from spiderweb.exceptions import ConfigError


def _parse_host(value: str) -> tuple[str, int | None] | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9.-]+)(?::([0-9]+))?", value)
    if match is None:
        return None
    hostname, port_text = match.groups()
    if hostname.startswith("["):
        try:
            hostname = f"[{IPv6Address(hostname[1:-1]).compressed}]"
        except ValueError:
            return None
    else:
        hostname = hostname.lower()
        if len(hostname) > 253 or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in hostname.split(".")
        ):
            return None
    port = None
    if port_text is not None:
        port_text = port_text.lstrip("0") or "0"
        if len(port_text) > 5 or int(port_text) > 65535:
            return None
        port = int(port_text)
    return hostname, port


def compile_allowed_hosts(hosts: Sequence[str | re.Pattern]) -> list[re.Pattern]:
    message = (
        "allowed_hosts must be a sequence of hostnames with optional ports,"
        " '*', leading '*.' subdomain wildcards, or compiled string regexes."
    )
    if not isinstance(hosts, Sequence) or isinstance(hosts, (str, bytes)):
        raise ConfigError(message)
    patterns = []
    for rule in hosts:
        if isinstance(rule, re.Pattern):
            if not isinstance(rule.pattern, str):
                raise ConfigError(message)
            patterns.append(rule)
            continue
        if rule == "*":
            patterns.append(re.compile(r".*"))
            continue
        subdomains = isinstance(rule, str) and rule.startswith("*.")
        parsed = _parse_host(rule[2:] if subdomains else rule)
        if parsed is None:
            raise ConfigError(message)
        hostname, port = parsed
        if subdomains:
            if hostname.startswith("["):
                raise ConfigError(message)
            try:
                ip_address(hostname)
            except ValueError:
                pass
            else:
                raise ConfigError(message)
        pattern = re.escape(hostname)
        if subdomains:
            pattern = rf"(?:[a-z0-9-]+\.)+{pattern}"
        pattern += rf":{port}" if port is not None else r"(?::[0-9]+)?"
        patterns.append(re.compile(pattern))
    return patterns


def is_allowed_host(value: str, patterns: Sequence[re.Pattern]) -> bool:
    parsed = _parse_host(value)
    if parsed is None:
        return False
    hostname, port = parsed
    authority = f"{hostname}:{port}" if port is not None else hostname
    return any(pattern.fullmatch(authority) is not None for pattern in patterns)
