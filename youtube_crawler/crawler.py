from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

from . import parse
from .client import Blocked, Client, NetworkError, NotFound, YouTubeError
from .models import Playlist, Video

SHOW_UNAVAILABLE = "wgYCCAA="
# A channel's uploads are playlists too: UC<id> is the channel, UU<id> its uploads, and so on.
CHANNEL_TABS = {"": "UU", "featured": "UU", "videos": "UULF", "shorts": "UUSH", "streams": "UULV"}
# What reading a page raises when YouTube has changed its format.
FORMAT_ERRORS = (LookupError, TypeError, AttributeError, ValueError)
FORMAT_CHANGED = (
    "the page format has probably changed. "
    "Please report it: https://github.com/jasperan/youtube-crawler/issues"
)
NO_REASON = "YouTube sent no reason"
REASON_TRIES = 3  # YouTube leaves out why a video is unavailable at random


def crawl(
    target: str,
    *,
    details: bool = True,
    dislikes: bool = False,
    limit: int | None = None,
    workers: int = 4,
) -> Playlist:
    """Crawl a playlist or channel and return it with its videos."""
    client = Client()
    playlist = list_videos(target, client, limit=limit)
    if details:
        for _ in fetch_details(playlist.videos, client, dislikes=dislikes, workers=workers):
            pass
    return playlist


def playlist_id(target: str, client: Client) -> str:
    """Accept a playlist or channel URL, a playlist or channel ID, or an @handle."""
    target = target.strip()
    if re.fullmatch(r"UC[\w-]{22}", target):
        return "UU" + target[2:]
    if re.fullmatch(r"(PL|UU|OL|FL|LL|RD|WL)[\w-]*", target):
        return target
    if target.startswith("@"):
        target = "https://www.youtube.com/" + target
    try:
        url = urlsplit(target if "://" in target else "https://" + target)
        host = (url.hostname or "").lower()
    except ValueError as e:
        raise YouTubeError(f"not a valid URL: {target}") from e
    if host != "youtu.be" and host != "youtube.com" and not host.endswith(".youtube.com"):
        hint = f" (for the channel, write @{target})" if re.fullmatch(r"[\w.-]+", target) else ""
        raise YouTubeError(f"not a YouTube playlist or channel: {target or 'empty'}{hint}")
    if "list" in (query := parse_qs(url.query)):
        return query["list"][0]
    parts = [p for p in url.path.split("/") if p]
    if host == "youtu.be" or not parts or parts[0] in ("watch", "shorts", "live", "playlist"):
        raise YouTubeError(
            "that link has no playlist in it (no list=...). If it had one, put the URL in quotes: "
            "the shell cuts it at the first &"
        )
    if parts[0] == "browse" and parts[-1].startswith("VL"):  # YouTube Music
        return parts[-1][2:]
    if parts[0] == "channel" and len(parts) > 1:
        channel, tab = parts[1], parts[2:]
    else:
        base = 1 if parts[0].startswith("@") else 2
        tab = parts[base:]
        try:
            page = client.youtube(
                "navigation/resolve_url", url="https://www.youtube.com/" + "/".join(parts[:base])
            )
        except NotFound:
            page = {}
        channel = parse.find(page, "browseId")
    if not channel or not channel.startswith("UC"):
        raise YouTubeError(f"no such channel: {target}")
    if (name := tab[0] if tab else "") not in CHANNEL_TABS:
        raise YouTubeError(f"cannot crawl the {name} tab of a channel, only videos, shorts and streams")
    return CHANNEL_TABS[name] + channel[2:]


def list_videos(
    target: str,
    client: Client | None = None,
    *,
    limit: int | None = None,
    on_page: Callable[[Playlist], None] = lambda playlist: None,
) -> Playlist:
    """List every entry, including deleted and private ones, without per-video details."""
    client = client or Client()
    pid = playlist_id(target, client)
    try:
        page = client.youtube("browse", browseId="VL" + pid, params=SHOW_UNAVAILABLE)
    except NotFound as e:
        raise YouTubeError(f"no such playlist: {pid} (is the ID complete?)") from e
    if error := parse.playlist_error(page):
        hint = " Mixes (RD...), Watch later and Liked videos only exist for the signed-in user."
        raise YouTubeError(f"YouTube says: {error}{hint if pid[:2] in ('RD', 'WL', 'LL') else ''}")
    try:
        playlist = Playlist(pid, *parse.playlist_header(page))
        seen = set()
        while True:
            videos, token = parse.playlist_items(page)
            playlist.videos += videos
            on_page(playlist)
            if not token or token in seen or (limit and len(playlist.videos) >= limit):
                break
            seen.add(token)
            page = client.youtube("browse", continuation=token)
    except NotFound as e:
        raise YouTubeError(f"YouTube broke off the list after {len(playlist.videos)} videos") from e
    except FORMAT_ERRORS as e:
        raise YouTubeError(f"cannot read the playlist ({e!r}); {FORMAT_CHANGED}") from e
    if not playlist.videos and playlist.expected != 0:
        raise YouTubeError(f"no videos found where YouTube reports some; {FORMAT_CHANGED}")
    if limit:
        del playlist.videos[limit:]
    for position, video in enumerate(playlist.videos, 1):
        video.position = position
        video.channel = video.channel or (playlist.channel if video.title else None)
    return playlist


def fetch_details(
    videos: Iterable[Video], client: Client | None = None, *, dislikes: bool = False, workers: int = 4
) -> Iterable[Video]:
    """Fill in the videos in place, yielding each one when it is done (not in playlist order).

    Stops with an exception when YouTube blocks or cannot be reached: the rest would fail too.
    A video that was not finished keeps the status "listed".
    """
    client = client or Client()
    no_dislikes = threading.Event()

    def fetch(video: Video) -> Video:
        result = replace(video)
        try:
            _watch_page(result, client)
        except (Blocked, NetworkError):
            raise
        except (YouTubeError, *FORMAT_ERRORS) as e:
            result.status = "failed"
            result.note = str(e) if isinstance(e, YouTubeError) else f"unexpected page format: {e!r}"
        if dislikes and result.status == "ok" and not no_dislikes.is_set():
            try:
                result.dislikes_estimate = client.dislikes(video.id)
            except YouTubeError:  # an optional extra: do without it for the rest of the crawl
                no_dislikes.set()
        vars(video).update(vars(result))
        return video

    pool = ThreadPoolExecutor(workers)
    try:
        for future in as_completed([pool.submit(fetch, v) for v in videos]):
            yield future.result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _watch_page(video: Video, client: Client) -> None:
    for _ in range(REASON_TRIES):
        page = client.youtube("next", videoId=video.id)
        parse.apply_details(video, page)
        if video.status != "unavailable" or video.note:
            break
    else:
        video.note = NO_REASON
    if video.status == "ok" and (token := parse.comments_token(page)):
        # The watch page rounds the count ("4.1K"); the heading of the comment section does not.
        video.comments = parse.comments(client.youtube("next", continuation=token))
