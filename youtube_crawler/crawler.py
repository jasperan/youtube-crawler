from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import parse_qs, urlsplit

from . import parse
from .client import Blocked, Client, NetworkError, NotFound, YouTubeError
from .models import Playlist, Video

SHOW_UNAVAILABLE = "wgYCCAA="
# A channel's uploads are playlists too: UC<id> is the channel, UU<id> its uploads, and so on.
CHANNEL_TABS = {"videos": "UULF", "shorts": "UUSH", "streams": "UULV"}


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
    url = urlsplit(target if "://" in target else "https://" + target)
    host = (url.hostname or "").lower()
    if host != "youtu.be" and host != "youtube.com" and not host.endswith(".youtube.com"):
        raise YouTubeError(f"not a YouTube playlist or channel: {target}")
    if "list" in (query := parse_qs(url.query)):
        return query["list"][0]
    parts = [p for p in url.path.split("/") if p]
    if host == "youtu.be" or not parts or parts[0] in ("watch", "shorts", "live", "playlist"):
        raise YouTubeError(
            "that link has no playlist in it (no list=...). If it had one, put the URL in quotes: "
            "the shell cuts it at the first &"
        )
    channel = None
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
    return CHANNEL_TABS.get(tab[0] if tab else "", "UU") + channel[2:]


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
    if limit:
        del playlist.videos[limit:]
    for position, video in enumerate(playlist.videos, 1):
        video.position = position
        video.channel = video.channel or (playlist.channel if video.title else None)
    if not playlist.videos and playlist.expected != 0:
        raise YouTubeError(
            "no videos found where YouTube reports some; the page format has probably changed. "
            "Please report it: https://github.com/jasperan/youtube-crawler/issues"
        )
    return playlist


def fetch_details(
    videos: Iterable[Video], client: Client | None = None, *, dislikes: bool = False, workers: int = 4
) -> Iterable[Video]:
    """Fill in the videos in place, yielding each one when it is done (not in playlist order).

    Stops with an exception when YouTube blocks or cannot be reached: the rest would fail too.
    """
    client = client or Client()

    def fetch(video: Video) -> Video:
        try:
            page = client.youtube("next", videoId=video.id)
            parse.apply_details(video, page)
            # The watch page rounds from 1,000 up ("4.1K"); the comment section does not.
            if (video.comments or 0) >= 1000 and (token := parse.comments_token(page)):
                section = client.youtube("next", continuation=token)
                video.comments = parse.exact_comments(section) or video.comments
            if dislikes and video.status == "ok":
                video.dislikes_estimate = client.dislikes(video.id)
        except (Blocked, NetworkError):
            raise
        except YouTubeError as e:
            video.status, video.note = "failed", str(e)
        return video

    pool = ThreadPoolExecutor(workers)
    try:
        for future in as_completed([pool.submit(fetch, v) for v in videos]):
            yield future.result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
