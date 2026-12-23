"""
SSRF guard for /responses input URLs.

The model server fetches the URLs a /responses request carries (an asr
request's ``input_audio.audio_url``, for example) itself, so a caller could
point it at internal addresses. Before the request is forwarded every URL in
``input`` must be a ``data:`` URL, or an http(s) URL whose host resolves only
to public addresses.

The model server follows redirects (checked against the indic-conformer ASR
server: a 301 and a 302 were both followed), so a public URL could redirect
it to an internal one. The guard therefore follows each URL's redirects
itself, without reading the body, checks every hop the same way, and the
model is sent the final URL, which answered 2xx. A redirect to a
non-public host, a non-http(s) scheme, more than _MAX_REDIRECTS hops, a URL
this service can't reach, or one that answers neither 2xx nor a redirect
(which might redirect the model, if the server answers it differently) is
refused.

The model server fetches again later, so a host whose DNS, or whose answer
(a server can redirect the model's client but not ours), changes between our
check and its fetch is not caught here. The model server must not follow
redirects to, or be able to reach, internal addresses for that.
"""
import asyncio
import ipaddress
import socket
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import httpx

_ALLOWED_SCHEMES = {"http", "https"}
_INPUT_PARAM = "input"
_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_PROBE_TIMEOUT = httpx.Timeout(10.0)


def _input_urls(value: Any) -> Iterator[str]:
    """Every string under a key ending in ``url`` (audio_url, file_url,
    image_url, url), at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            if _is_url_field(key, item):
                yield item
            else:
                yield from _input_urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from _input_urls(item)


def _is_url_field(key: Any, item: Any) -> bool:
    return isinstance(item, str) and str(key).lower().endswith("url")


def _replace_urls(value: Any, final: Dict[str, str]) -> Any:
    """``value`` with each URL field replaced by its entry in ``final``."""
    if isinstance(value, dict):
        return {
            key: final.get(item, item) if _is_url_field(key, item) else _replace_urls(item, final)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_replace_urls(item, final) for item in value]
    return value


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


def _is_data_url(url: str) -> bool:
    return url.strip().lower().startswith("data:")


async def _url_error(url: str) -> Optional[str]:
    """Why the model server must not fetch ``url`` (one hop), else None."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return "An input URL is not a valid URL."
    if parts.scheme.lower() not in _ALLOWED_SCHEMES or not host:
        return "Input URLs must be http(s) URLs with a host, or data: URLs."
    try:
        addresses = await _host_addresses(host)
    except (OSError, UnicodeError):
        return f"Input URL host '{host}' cannot be resolved."
    if not addresses or not all(_is_public(a) for a in addresses):
        return f"Input URL host '{host}' is not a public address."
    return None


class _NotFetchable(Exception):
    """The URL answered neither 2xx nor a redirect with a Location."""


async def _redirect_location(url: str, transport: Optional[httpx.AsyncBaseTransport] = None) -> Optional[str]:
    """The Location ``url`` redirects to, or None when it answers 2xx. Only
    the status and headers are read, never the body. Raises httpx.HTTPError
    when ``url`` can't be reached, _NotFetchable on any other answer."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=_PROBE_TIMEOUT, transport=transport) as client:
        async with client.stream("GET", url) as response:
            status = response.status_code
            location = response.headers.get("location")
    if 200 <= status < 300:
        return None
    if status in _REDIRECT_STATUSES and location:
        return location
    raise _NotFetchable(status)


async def _final_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    """``(final_url, None)`` after following ``url``'s redirects with every
    hop checked, or ``(None, reason)`` when one must not be fetched."""
    for _ in range(_MAX_REDIRECTS + 1):
        error = await _url_error(url)
        if error:
            return None, error
        try:
            location = await _redirect_location(url)
        except httpx.HTTPError:
            return None, f"Input URL host '{urlsplit(url).hostname}' could not be reached."
        except _NotFetchable as exc:
            return None, f"Input URL host '{urlsplit(url).hostname}' answered HTTP {exc.args[0]}."
        if location is None:
            return url, None
        url = urljoin(url, location)
    return None, f"An input URL redirects more than {_MAX_REDIRECTS} times."


async def check_responses_input_urls(payload: Any) -> Tuple[Optional[Tuple[str, str]], Any]:
    """``(error, payload)``. ``error`` is ``(param, message)`` when a URL in
    the request's ``input`` must not be fetched by the model server, else
    None; ``payload`` then has each URL replaced by its final, checked one."""
    if not isinstance(payload, dict):
        return None, payload
    final: Dict[str, str] = {}
    for url in _input_urls(payload.get("input")):
        if url in final or _is_data_url(url):
            continue
        resolved, error = await _final_url(url)
        if error:
            return (_INPUT_PARAM, error), payload
        final[url] = resolved
    if all(src == dst for src, dst in final.items()):
        return None, payload
    return None, {**payload, "input": _replace_urls(payload["input"], final)}
