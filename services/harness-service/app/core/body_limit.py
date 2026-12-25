"""A cap on request body size for every route, counted as the body arrives."""

from ai4i_core.exceptions import AppError
from starlette.types import ASGIApp, Message, Receive, Scope, Send


def body_too_large(limit: int) -> AppError:
    return AppError(f"The request body is larger than {limit} bytes.", code="PAYLOAD_TOO_LARGE", status_code=413)


class BodySizeLimitMiddleware:
    """Refuses (413) a body above ``max_bytes`` when the route reads it: at once when
    Content-Length declares more, else as soon as the received bytes pass the cap, so a
    chunked body is never buffered (or spooled to disk) past it."""

    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length", b"")
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            if declared.isdigit() and int(declared) > self.max_bytes:
                raise body_too_large(self.max_bytes)
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise body_too_large(self.max_bytes)
            return message

        await self.app(scope, limited_receive, send)
