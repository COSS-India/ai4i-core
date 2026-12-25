"""Egress guard for tenant-registered tool upstreams (impl-contract.md §3.3).

The check runs on the address that is actually connected to:
``PinnedTransport`` resolves the host once, rejects it if any resolved
address is non-public, then rewrites the request URL to that IP. The
original hostname stays in the ``Host`` header and is passed to TLS as the
SNI / certificate-verification name (httpcore ``sni_hostname`` extension),
so a second DNS answer can never be connected to (DNS-rebinding safe).

Redirects are never followed by httpx. ``EgressSession`` follows at most
three hops itself, and each hop goes through the same transport, so every
hop's resolved address is checked again.
"""

import asyncio
import ipaddress
import socket
from contextlib import asynccontextmanager
from typing import AsyncIterator, Awaitable, Callable, Iterable, Optional
from urllib.parse import urljoin

import httpx

from app.core.egress_config import EgressSettings
from app.core.limits import UPSTREAM_REQUEST_MAX_BYTES

MAX_REDIRECTS = 3
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_DEFAULT_PORTS = {"http": 80, "https": 443}

Resolver = Callable[[str, int], Awaitable[list[str]]]


class EgressDenied(Exception):
    """The destination is not allowed. The message is safe to return to the model."""


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise EgressDenied(f"Cannot resolve host '{host}'") from exc
    return list(dict.fromkeys(info[4][0] for info in infos))


class EgressPolicy:
    def __init__(
        self,
        allow_hosts: Iterable[str] = (),
        deny_cidrs: Iterable[str] = (),
        resolver: Resolver = system_resolver,
    ):
        self._allow_hosts = frozenset(h.lower() for h in allow_hosts)
        self._deny_networks = [ipaddress.ip_network(c, strict=False) for c in deny_cidrs]
        self._resolver = resolver

    def is_allow_listed(self, host: str, port: int) -> bool:
        host = host.lower()
        return host in self._allow_hosts or f"{host}:{port}" in self._allow_hosts

    def check_url(self, url: httpx.URL) -> None:
        """Scheme and host checks that need no DNS."""
        if not url.host:
            raise EgressDenied("URL has no host")
        if url.scheme not in _DEFAULT_PORTS:
            raise EgressDenied(f"URL scheme '{url.scheme}' is not allowed")
        if url.scheme != "https" and not self.is_allow_listed(url.host, _port(url)):
            raise EgressDenied("Only https upstreams are allowed")

    def is_blocked_ip(self, raw: str) -> bool:
        ip = ipaddress.ip_address(raw.split("%", 1)[0])
        if isinstance(ip, ipaddress.IPv6Address):
            mapped = ip.ipv4_mapped or ip.sixtofour
            if mapped is not None:
                ip = mapped
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            # is_global is False for loopback, RFC 1918, link-local (incl.
            # 169.254.169.254), CGNAT 100.64/10, ULA fc00::/7 and documentation ranges.
            return True
        return any(ip in net for net in self._deny_networks)

    async def resolve_pinned(self, url: httpx.URL) -> Optional[str]:
        """Return the IP to connect to, or None when the host is allow-listed."""
        self.check_url(url)
        host = url.host
        port = _port(url)
        if self.is_allow_listed(host, port):
            return None
        addresses = await self._resolver(host, port)
        if not addresses:
            raise EgressDenied(f"Cannot resolve host '{host}'")
        for address in addresses:
            if self.is_blocked_ip(address):
                raise EgressDenied(f"Host '{host}' resolves to a non-public address")
        return addresses[0]


def _port(url: httpx.URL) -> int:
    return url.port or _DEFAULT_PORTS.get(url.scheme, 0)


def origin(url: httpx.URL) -> tuple[str, str, int]:
    """(scheme, host, port): what a credential is scoped to."""
    return (url.scheme, (url.host or "").lower(), _port(url))


class PinnedTransport(httpx.AsyncBaseTransport):
    """Checks and pins the connected IP for every request it sends."""

    def __init__(self, policy: EgressPolicy, inner: httpx.AsyncBaseTransport):
        self._policy = policy
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        original_host = request.url.host
        ip = await self._policy.resolve_pinned(request.url)
        if ip is not None:
            # Host header was set from the original URL when the request was built.
            request.url = request.url.copy_with(host=ip)
            if request.url.scheme == "https":
                request.extensions = {**request.extensions, "sni_hostname": original_host}
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


TransportFactory = Callable[[], httpx.AsyncBaseTransport]


class EgressSession:
    """Per-call set of pinned clients, one per origin, closed together.

    One client per origin keeps a TLS connection from ever being reused for a
    different hostname that happens to share an IP.
    """

    def __init__(
        self,
        policy: EgressPolicy,
        transport_factory: TransportFactory,
        timeout_s: float,
        max_body_bytes: int,
    ):
        self._policy = policy
        self._transport_factory = transport_factory
        self._timeout = httpx.Timeout(timeout_s)
        self.max_body_bytes = max_body_bytes
        self._clients: dict[tuple[str, str, int], httpx.AsyncClient] = {}

    async def __aenter__(self) -> "EgressSession":
        return self

    async def __aexit__(self, *exc) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()

    def _client_for(self, url: httpx.URL) -> httpx.AsyncClient:
        key = origin(url)
        client = self._clients.get(key)
        if client is None:
            client = httpx.AsyncClient(
                transport=PinnedTransport(self._policy, self._transport_factory()),
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
            )
            self._clients[key] = client
        return client

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        content: Optional[bytes] = None,
        credential_headers: Iterable[str] = (),
    ) -> AsyncIterator[httpx.Response]:
        """Send a request, following up to MAX_REDIRECTS hops; yields the final response.

        Credential headers are dropped when a redirect leaves the original origin.
        """
        if content is not None and len(content) > self.max_body_bytes:
            raise RequestTooLarge(f"Request body exceeds {self.max_body_bytes} bytes")
        current = httpx.URL(url)
        start = origin(current)
        # Uncompressed bodies only: the size caps count decoded bytes, and a few
        # compressed bytes can decode to gigabytes before the first check.
        hop_headers = {k: v for k, v in headers.items() if k.lower() != "accept-encoding"}
        hop_headers["Accept-Encoding"] = "identity"
        strip = {h.lower() for h in credential_headers}
        for hop in range(MAX_REDIRECTS + 1):
            client = self._client_for(current)
            request = client.build_request(method, current, headers=hop_headers, content=content)
            response = await client.send(request, stream=True)
            location = response.headers.get("location")
            if response.status_code not in _REDIRECT_STATUSES or not location:
                encoding = response.headers.get("content-encoding", "").strip().lower()
                if encoding not in ("", "identity"):
                    await response.aclose()
                    raise httpx.DecodingError(f"Compressed response refused (Content-Encoding: {encoding})", request=request)
                try:
                    yield response
                finally:
                    await response.aclose()
                return
            await response.aclose()
            if hop == MAX_REDIRECTS:
                raise EgressDenied(f"More than {MAX_REDIRECTS} redirects")
            current = httpx.URL(urljoin(str(current), location))
            if origin(current) != start:
                hop_headers = {k: v for k, v in hop_headers.items() if k.lower() not in strip}
            if response.status_code == 303 or (
                response.status_code in (301, 302) and method.upper() == "POST"
            ):
                method = "GET"
                content = None
                hop_headers = {k: v for k, v in hop_headers.items() if k.lower() != "content-type"}


class RequestTooLarge(Exception):
    pass


async def read_capped(response: httpx.Response, cap: int) -> tuple[bytes, bool]:
    """Read at most ``cap`` bytes of the body. Returns (body, exceeded)."""
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        room = cap - len(buf)
        if len(chunk) > room:
            buf.extend(chunk[:room])
            return bytes(buf), True
        buf.extend(chunk)
    return bytes(buf), False


def default_transport_factory(proxy: Optional[str]) -> TransportFactory:
    def factory() -> httpx.AsyncBaseTransport:
        return httpx.AsyncHTTPTransport(proxy=proxy or None, retries=0)

    return factory


EgressSessionFactory = Callable[[float], EgressSession]


def build_egress(
    cfg: EgressSettings,
    transport_factory: Optional[TransportFactory] = None,
    resolver: Resolver = system_resolver,
) -> tuple[EgressPolicy, EgressSessionFactory]:
    """The egress policy from EGRESS_* and a factory for one call's session (timeout in seconds)."""
    policy = EgressPolicy(allow_hosts=cfg.egress_allow_host_set, deny_cidrs=cfg.egress_deny_cidr_list, resolver=resolver)
    transports = transport_factory or default_transport_factory(cfg.egress_proxy_url)

    def session(timeout_s: float) -> EgressSession:
        return EgressSession(policy, transports, timeout_s, UPSTREAM_REQUEST_MAX_BYTES)

    return policy, session
