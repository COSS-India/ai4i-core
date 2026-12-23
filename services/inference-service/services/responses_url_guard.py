"""
SSRF guard for /responses input URLs.

The model server fetches the URLs a /responses request carries (an asr
request's ``input_audio.audio_url``, for example) itself, so a caller could
point it at internal addresses. Before the request is forwarded every URL in
``input`` must be a ``data:`` URL, or an http(s) URL whose host resolves only
to public addresses.

The model server resolves the host again when it fetches, so a host whose DNS
changes between the two lookups is not caught here; the model server's own
egress rules are the backstop for that.
"""
import asyncio
import ipaddress
import socket
from typing import Any, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

_ALLOWED_SCHEMES = {"http", "https"}
_INPUT_PARAM = "input"


def _input_urls(value: Any) -> Iterator[str]:
    """Every string under a key ending in ``url`` (audio_url, file_url,
    image_url, url), at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, str) and str(key).lower().endswith("url"):
                yield item
            else:
                yield from _input_urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from _input_urls(item)


async def _host_addresses(host: str) -> List[str]:
    """The addresses ``host`` resolves to (an IP literal resolves to itself)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_global and not ip.is_multicast


async def _url_error(url: str) -> Optional[str]:
    """Why the model server must not fetch ``url``, else None."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return "An input URL is not a valid URL."
    scheme = parts.scheme.lower()
    if scheme == "data":
        return None
    if scheme not in _ALLOWED_SCHEMES or not host:
        return "Input URLs must be http(s) URLs with a host, or data: URLs."
    try:
        addresses = await _host_addresses(host)
    except (OSError, UnicodeError):
        return f"Input URL host '{host}' cannot be resolved."
    if not addresses or not all(_is_public(a) for a in addresses):
        return f"Input URL host '{host}' is not a public address."
    return None


async def responses_input_url_error(payload: Any) -> Optional[Tuple[str, str]]:
    """``(param, message)`` when a URL in the request's ``input`` must not be
    fetched by the model server, else None."""
    if not isinstance(payload, dict):
        return None
    for url in _input_urls(payload.get("input")):
        message = await _url_error(url)
        if message:
            return _INPUT_PARAM, message
    return None
