"""Shared validation for URLs that may reach the public network."""

import ipaddress
import re
import socket
from urllib.parse import urlsplit


def public_domain(host):
    return (
        isinstance(host, str)
        and len(host) <= 110
        and not host.endswith((".example", ".invalid", ".localhost", ".local", ".test", ".onion", ".internal"))
        and bool(re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", host))
    )


def validate_public_url(url: str, *, resolver=None) -> tuple:
    """Validate a public HTTP(S) URL and resolve it to global IP addresses.

    The caller must use the returned addresses (rather than resolving the host
    again) or perform the same validation on every redirect hop.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as error:
        raise ValueError("通用采集只接受公开网页地址") from error
    host = parts.hostname
    default_port = 443 if parts.scheme == "https" else 80
    if (
        parts.scheme not in {"http", "https"}
        or not public_domain(host)
        or parts.username is not None
        or parts.password is not None
        or port not in (None, default_port)
    ):
        raise ValueError("通用采集只接受公开网页地址")
    lookup = resolver or socket.getaddrinfo
    addresses = lookup(host, default_port, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError("通用采集只连接公开网络地址")
    return parts, [str(ip) for ip in ips]
