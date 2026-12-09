"""Client for the local ActivityWatch server (REST API v0).

ActivityWatch is the activity store: watchers send it heartbeats, and it merges
heartbeats with the same data into one event with a duration.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime

BASE = "http://127.0.0.1:5600"

# method, full URL, JSON body or None -> parsed JSON answer (None when there is no body).
Send = Callable[[str, str, object], object]


class AwError(RuntimeError):
    """The ActivityWatch server did not answer, or refused the request."""


def http_send(method: str, url: str, body: object) -> object:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            text = answer.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 304:  # "bucket already exists"
            return None
        raise AwError(f"ActivityWatch answered HTTP {exc.code} for {method} {url}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as exc:
        raise AwError(f"ActivityWatch is not answering at {url}: {type(exc).__name__}") from None
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise AwError(f"ActivityWatch sent something that is not JSON for {url}") from None


def stamp(moment: datetime) -> str:
    """Timestamp in the form ActivityWatch stores: ISO 8601 with the offset."""
    return moment.isoformat()


class Client:
    def __init__(self, base: str = BASE, send: Send = http_send) -> None:
        self._base = base.rstrip("/") + "/api/0"
        self._send = send

    def _url(self, path: str, **query: object) -> str:
        url = self._base + path
        params = {k: v for k, v in query.items() if v is not None}
        return f"{url}?{urllib.parse.urlencode(params)}" if params else url

    def ensure_bucket(self, bucket: str, kind: str, client: str, host: str) -> None:
        """Create the bucket when it does not exist yet."""
        body = {"client": client, "type": kind, "hostname": host}
        self._send("POST", self._url(f"/buckets/{bucket}"), body)

    def heartbeat(
        self, bucket: str, at: datetime, data: dict, pulsetime: float, duration: float = 0.0
    ) -> None:
        """Report that `data` held from `at` for `duration` seconds.

        The server extends the bucket's last event when that event has the same data and
        ended at most `pulsetime` seconds before `at`; otherwise it starts a new event.
        """
        body = {"timestamp": stamp(at), "duration": duration, "data": data}
        self._send("POST", self._url(f"/buckets/{bucket}/heartbeat", pulsetime=pulsetime), body)

    def buckets(self) -> dict:
        answer = self._send("GET", self._url("/buckets/"), None)
        if not isinstance(answer, dict):
            raise AwError("ActivityWatch sent an unexpected bucket list")
        return answer

    def events(
        self,
        bucket: str,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        """Events of a bucket, newest first."""
        url = self._url(
            f"/buckets/{bucket}/events",
            start=stamp(start) if start else None,
            end=stamp(end) if end else None,
            limit=limit,
        )
        answer = self._send("GET", url, None)
        if not isinstance(answer, list):
            raise AwError(f"ActivityWatch sent unexpected events for {bucket}")
        return [event for event in answer if isinstance(event, dict)]
