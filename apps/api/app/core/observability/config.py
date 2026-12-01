"""Explicit opt-in destinations for the private telemetry plane."""

from typing import Literal
from urllib.parse import urlsplit


def valid_origin(
    origin: str, environment: Literal["local", "test", "staging", "production"], *, tls: bool
) -> bool:
    from app.security.egress import HOSTNAME

    try:
        url = urlsplit(origin)
        host = url.hostname
        if url.scheme not in {"https", "http"} or host is None:
            return False
        if not url.netloc.isascii() or url.username is not None or url.password is not None:
            return False
        if url.port == 0 or any(item in origin for item in ("?", "#", "\\", "\r", "\n", "\t", " ")):
            return False
        if url.path:
            return False
        private_local = environment in {"local", "test"} and host in {
            "otel-collector",
            "localhost",
            "127.0.0.1",
        }
        if not private_local and not HOSTNAME.fullmatch(host):
            return False
        return url.scheme == "https" or (not tls and private_local)
    except ValueError:
        return False
