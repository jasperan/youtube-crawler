"""HTTP access to the JSON endpoints that youtube.com itself calls."""

from __future__ import annotations

import gzip
import json
import threading
import time
import urllib.error
import urllib.request
from http.client import HTTPException

BASE = "https://www.youtube.com/youtubei/v1/"
# English is fixed because dates and counts are parsed from the page text.
CONTEXT = {"client": {"clientName": "WEB", "clientVersion": "2.20250101.00.00", "hl": "en", "gl": "US"}}
HEADERS = {
    "Content-Type": "application/json",
    "Accept-Encoding": "gzip",
    "User-Agent": "youtube-crawler (+https://github.com/jasperan/youtube-crawler)",
}
DISLIKES_URL = "https://returnyoutubedislikeapi.com/votes?videoId="
DISLIKES_INTERVAL = 0.61  # the service allows 100 requests per minute


class YouTubeError(Exception):
    """Something the user should read; the message is complete on its own."""


class NetworkError(YouTubeError):
    """The server could not be reached."""


class Blocked(YouTubeError):
    """The server keeps refusing requests because there were too many."""


class NotFound(YouTubeError):
    """The server does not know the thing that was asked for."""


class Client:
    def __init__(self, timeout: float = 20, retries: int = 3, backoff: float = 1.0):
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self._dislikes_lock = threading.Lock()
        self._next_dislikes = 0.0

    def youtube(self, endpoint: str, **body) -> dict:
        data = json.dumps({"context": CONTEXT, **body}).encode()
        return self._json(urllib.request.Request(f"{BASE}{endpoint}?prettyPrint=false", data, HEADERS))

    def dislikes(self, video_id: str) -> int | None:
        """The estimate of returnyoutubedislike.com; YouTube stopped publishing dislikes in 2021."""
        with self._dislikes_lock:
            slot = max(time.monotonic(), self._next_dislikes)
            self._next_dislikes = slot + DISLIKES_INTERVAL
        time.sleep(max(0, slot - time.monotonic()))
        headers = {k: v for k, v in HEADERS.items() if k != "Content-Type"}
        try:
            return self._json(urllib.request.Request(DISLIKES_URL + video_id, headers=headers)).get(
                "dislikes"
            )
        except NotFound:
            return None

    def _json(self, request: urllib.request.Request) -> dict:
        host = request.host
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                    if response.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                return json.loads(raw)
            except urllib.error.HTTPError as e:
                if e.code in (400, 404):
                    raise NotFound(f"{host} does not know this ID (HTTP {e.code})") from e
                if e.code == 429:
                    error: YouTubeError = Blocked(f"{host} is refusing requests (HTTP 429, too many)")
                elif e.code >= 500:
                    error = NetworkError(f"{host} answered HTTP {e.code}")
                else:
                    raise YouTubeError(f"{host} rejected the request (HTTP {e.code})") from e
            except (OSError, HTTPException, EOFError, ValueError) as e:
                error = NetworkError(f"cannot reach {host}: {getattr(e, 'reason', None) or e}")
            if attempt < self.retries:
                time.sleep(self.backoff * 2**attempt)
        raise error
