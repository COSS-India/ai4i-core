"""Output cap on tool results."""


def truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    """Cut ``text`` to at most ``max_bytes`` UTF-8 bytes without splitting a character."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    # The source is valid UTF-8, so only the last (cut) character can be incomplete.
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True
