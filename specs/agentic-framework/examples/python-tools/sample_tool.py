"""Sample custom Python tool: a template that shows every part of the format.

Attach this file in AI Switch under Tools > Register tool server > Python script
(or send it as "python_code" to POST /api/v1/tool-servers with source_type
"custom_python"). It becomes three draft tools: count_words, days_between and
split_text. Tools run in the platform's Python sandbox (Monty).

The rules:
  - The file has a top-level `class Tools`.
  - Each public method (sync or async) is one tool, named after the method.
  - Methods starting with `_` are helpers, not tools.
  - Each tool needs a docstring. The text before the first `:param` is the tool's
    description; each `:param name:` line describes one argument.
  - Type hints become the input schema. An argument with a default is optional.
  - Return a str or anything JSON can encode (dict, list, number ...).
  - Raise an exception to report a failure: the caller sees its message.
  - print() goes to the logs, not to the result.
  - Imports: the modules the sandbox has (asyncio, base64, collections, csv,
    dataclasses, datetime, decimal, hashlib, itertools, json, math, random, re,
    time, typing ...). No pip packages, no files, no environment variables.
  - Network: `await http_request(method, url, params=None, headers=None,
    json=None, data=None)` in an `async def` method; it returns a dict with
    status, headers, text and json. It does not raise on 4xx/5xx, so check
    status. See weather_tools.py, and failing_tools.py for errors.
  - API keys: never put them in the script. Register the server with
    endpoint_url and an API key; the platform adds it to requests to that
    host. See api_key_tools.py.
  - Not supported in the sandbox: class inheritance, `async with`.
"""

import asyncio
import re
from datetime import date
from typing import Literal, Optional


class Tools:
    def __init__(self):
        # Runs before every call. Keep it cheap and don't store secrets here.
        self.word_pattern = re.compile(r"\w+")

    def count_words(self, text: str, top: int = 5) -> dict:
        """Count the words in a text and list the most frequent ones.

        :param text: The text to analyse.
        :param top: How many of the most frequent words to return.
        """
        words = [w.lower() for w in self.word_pattern.findall(text)]
        counts: dict[str, int] = {}
        for word in words:
            counts[word] = counts.get(word, 0) + 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return {"total": len(words), "unique": len(counts), "top": ranked[: max(top, 0)]}

    def days_between(
        self,
        start: str,
        end: Optional[str] = None,
        unit: Literal["days", "weeks"] = "days",
    ) -> str:
        """Work out the time between two dates.

        :param start: The first date, as YYYY-MM-DD.
        :param end: The second date, as YYYY-MM-DD. Leave it out to use today.
        :param unit: Whether to answer in days or weeks.
        """
        first = self._parse_date(start)
        second = self._parse_date(end) if end else date.today()
        days = (second - first).days
        print(f"days_between: {first} -> {second} = {days} days")  # goes to the logs
        if unit == "weeks":
            return f"{days / 7:.1f} weeks"
        return f"{days} days"

    async def split_text(self, text: str, max_chars: int = 200, separators: list[str] = ["\n\n", ". ", " "]) -> list[str]:
        """Split a long text into chunks no longer than max_chars, breaking at separators where possible.

        :param text: The text to split.
        :param max_chars: The longest a chunk may be.
        :param separators: Where to prefer breaking, tried in order.
        """
        if max_chars < 1:
            raise ValueError("max_chars must be at least 1")
        await asyncio.sleep(0)  # async tools work the same way; await http_request(...) here
        chunks: list[str] = []
        rest = text.strip()
        while len(rest) > max_chars:
            cut = max((rest.rfind(sep, 0, max_chars) for sep in separators), default=-1)
            cut = cut + 1 if cut > 0 else max_chars
            chunks.append(rest[:cut].strip())
            rest = rest[cut:].strip()
        if rest:
            chunks.append(rest)
        return chunks

    def _parse_date(self, value: str) -> date:
        # A helper: starts with _, so it is not a tool and the model never sees it.
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{value!r} is not a date in YYYY-MM-DD form") from None
