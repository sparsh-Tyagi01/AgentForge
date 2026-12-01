"""Fail-closed policy and a direct, IP-pinned HTTPS adapter for read actions."""

import asyncio
import ipaddress
import json
import re
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil
from typing import Protocol
from urllib.parse import SplitResult, urlsplit
from uuid import UUID

import httpx
from pydantic import JsonValue, TypeAdapter, ValidationError

from app.core.observability.instrumentation import async_dependency, provider_status
from app.modules.nodes.contracts import NodeFault

HTTP_READ = "http.request.read"
MAX_RESPONSE_BYTES = 64 * 1024
MAX_DNS_ANSWERS = 32
FORBIDDEN_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".onion")
# Include platform addresses and transition ranges whose routing can be local
# despite globally formatted addresses.
SPECIAL_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "168.63.129.16/32",
        "192.0.0.0/24",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "2001::/32",
        "2002::/16",
    )
)
UNSAFE_PATH_ESCAPE = re.compile(r"%(?![0-9a-f]{2})|%(?:0[0-9a-f]|1[0-9a-f]|7f|25|2f|5c)", re.I)
HOSTNAME = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
JSON = TypeAdapter(JsonValue)


def https_target(url: str) -> SplitResult:
    try:
        target = urlsplit(url)
        if (
            len(url) <= 2048
            and url.startswith("https://")
            and url.isascii()
            and not any(ord(char) <= 32 or ord(char) == 127 for char in url)
            and not any(marker in url for marker in ("\\", "?", "#"))
            and target.hostname is not None
            and HOSTNAME.fullmatch(target.hostname)
            and not target.hostname.endswith(FORBIDDEN_SUFFIXES)
            and target.netloc in {target.hostname, f"{target.hostname}:443"}
            and not target.path.startswith("//")
            and not UNSAFE_PATH_ESCAPE.search(target.path)
        ):
            return target
    except ValueError:
        pass
    raise ValueError("Expected an HTTPS URL with a DNS hostname and no credentials or query")


def host_allowed(rules: Mapping[UUID, Sequence[str]], tenant: UUID, url: str) -> bool:
    try:
        return https_target(url).hostname in rules.get(tenant, ())
    except ValueError:
        return False


class HttpAction(Protocol):
    async def get_json(self, organization_id: UUID, url: str) -> JsonValue: ...


async def resolve(host: str) -> Sequence[str]:
    records = await asyncio.get_running_loop().getaddrinfo(
        host,
        443,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
    )
    return tuple(str(record[4][0]) for record in records)


def pinned_address(addresses: Sequence[str]) -> str:
    if not 1 <= len(addresses) <= MAX_DNS_ANSWERS or any("%" in item for item in addresses):
        raise NodeFault("EGRESS_DENIED")
    try:
        ips = [ipaddress.ip_address(address) for address in addresses]
    except ValueError as exc:
        raise NodeFault("EGRESS_DENIED") from exc
    # IPv4-only transport avoids IPv6 transition, synthesized and zone-address ambiguity.
    if any(
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or isinstance(ip, ipaddress.IPv6Address)
        and ip.ipv4_mapped is not None
        or any(ip.version == network.version and ip in network for network in SPECIAL_NETWORKS)
        for ip in ips
    ):
        raise NodeFault("EGRESS_DENIED")
    ipv4 = sorted({str(ip) for ip in ips if isinstance(ip, ipaddress.IPv4Address)})
    if not ipv4:
        raise NodeFault("EGRESS_DENIED")
    return ipv4[0]


def reject_constant(value: str) -> None:
    raise ValueError("Invalid JSON constant")


def unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def decode_json(data: bytes | bytearray | str) -> JsonValue:
    parsed = json.loads(data, parse_constant=reject_constant, object_pairs_hook=unique_object)
    return JSON.validate_python(parsed, strict=True)


def retry_after_seconds(value: str, at: datetime) -> int:
    if value.isascii() and value.isdecimal():
        return min(int(value), 86400) if len(value) <= 8 else 86400
    if not value or len(value) > 80:
        return 0
    try:
        due = parsedate_to_datetime(value)
        if due.tzinfo is None:
            return 0
        return min(86400, max(0, ceil((due - at).total_seconds())))
    except (ValueError, OverflowError):
        return 0


class PolicyHttpAction:
    def __init__(
        self,
        rules: Mapping[UUID, Sequence[str]],
        *,
        resolver: Callable[[str], Awaitable[Sequence[str]]] = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._rules = {tenant: tuple(hosts) for tenant, hosts in rules.items()}
        self._resolver = resolver
        self._transport = transport

    @async_dependency("tool.http")
    async def get_json(self, organization_id: UUID, url: str) -> JsonValue:
        if not host_allowed(self._rules, organization_id, url):
            raise NodeFault("EGRESS_DENIED")
        target = https_target(url)
        host = target.netloc.removesuffix(":443")
        try:
            async with asyncio.timeout(2):
                ip = pinned_address(await self._resolver(host))
            request = httpx.Request(
                "GET",
                f"https://{ip}{target.path or '/'}",
                headers={"Host": host, "Accept": "application/json", "Accept-Encoding": "identity"},
                extensions={
                    "sni_hostname": host,
                    "timeout": dict.fromkeys(("connect", "read", "write", "pool"), 4.0),
                },
            )
            # Use the transport directly to avoid ambient proxy, cookie, redirect and
            # request logging behavior from a higher-level HTTP client.
            transport = self._transport or httpx.AsyncHTTPTransport(trust_env=False, retries=0)
            async with asyncio.timeout(4), transport:
                response = await transport.handle_async_request(request)
                provider_status("tool.http", response.status_code)
                try:
                    return await self._response_json(response)
                finally:
                    await response.aclose()
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise NodeFault("TIMEOUT", retryable=True) from exc
        except (OSError, httpx.TransportError) as exc:
            raise NodeFault("HTTP_UNAVAILABLE", retryable=True) from exc

    @staticmethod
    async def _response_json(response: httpx.Response) -> JsonValue:
        if response.status_code in {429, 502, 503, 504}:
            raise NodeFault(
                "HTTP_UNAVAILABLE",
                retryable=True,
                retry_after_seconds=retry_after_seconds(
                    response.headers.get("retry-after", ""), datetime.now(UTC)
                ),
            )
        if not 200 <= response.status_code < 300:
            raise NodeFault("HTTP_REJECTED")
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        encoding = response.headers.get("content-encoding", "identity").lower()
        if content_type != "application/json" or encoding != "identity":
            raise NodeFault("HTTP_INVALID_RESPONSE")
        body = bytearray()
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                raise NodeFault("HTTP_INVALID_RESPONSE")
            body.extend(chunk)
        try:
            return decode_json(body)
        except (ValueError, ValidationError, RecursionError) as exc:
            raise NodeFault("HTTP_INVALID_RESPONSE") from exc
