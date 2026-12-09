"""Fetching one document over the web for a collector: a size cap and plain errors.

Errors name a label, never the address, because some addresses are secrets (a private
iCal link carries its own key). Some servers gzip the body unasked, so a gzip body is
unpacked, under the same cap.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
import zlib
from collections.abc import Mapping

MAX_BYTES = 5_000_000
USER_AGENT = "overview/0.1"


class FetchError(RuntimeError):
    """The document could not be fetched, or was larger than the cap."""


def get(url: str, label: str, max_bytes: int = MAX_BYTES) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
    )
    # `from None` everywhere: the original exception can carry the address.
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read(max_bytes + 1)
            encoding = response.headers.get("Content-Encoding", "")
    except urllib.error.HTTPError as exc:
        raise FetchError(f"{label}: HTTP {exc.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise FetchError(f"{label}: {type(exc).__name__}") from None
    return unpack(body, encoding, label, max_bytes)


def post_json(
    url: str, body: Mapping, headers: Mapping[str, str], label: str, max_bytes: int = MAX_BYTES
) -> object:
    """POST a JSON body and parse the JSON answer. Headers may carry a key: no error names
    them or the address."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={**headers, "User-Agent": USER_AGENT, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(max_bytes + 1)
            encoding = response.headers.get("Content-Encoding", "")
    except urllib.error.HTTPError as exc:
        raise FetchError(f"{label}: HTTP {exc.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise FetchError(f"{label}: {type(exc).__name__}") from None
    try:
        return json.loads(unpack(raw, encoding, label, max_bytes))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise FetchError(f"{label}: the answer is not JSON") from None


def unpack(body: bytes, encoding: str, label: str, max_bytes: int = MAX_BYTES) -> bytes:
    """The body as sent, gunzipped when it is gzip."""
    if encoding.lower() == "gzip" or body[:2] == b"\x1f\x8b":
        try:
            body = zlib.decompressobj(wbits=31).decompress(body, max_bytes + 1)
        except zlib.error:
            raise FetchError(f"{label}: broken gzip") from None
    if len(body) > max_bytes:
        raise FetchError(f"{label}: larger than {max_bytes} bytes")
    return body
