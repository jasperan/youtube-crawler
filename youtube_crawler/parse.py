"""Read YouTube's page JSON. Pure functions, no network.

YouTube renames these structures without notice, so look things up by key anywhere below a node
instead of by full path, and return None when something is missing.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urljoin, urlsplit

from .models import Video


def find_all(node, *keys: str) -> Iterator:
    """Every value stored under one of ``keys``, in document order."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in keys:
                yield value
            else:
                yield from find_all(value, *keys)
    elif isinstance(node, list):
        for item in node:
            yield from find_all(item, *keys)


def find(node, *keys: str, default=None):
    return next(find_all(node, *keys), default)


def text(node) -> str | None:
    """YouTube has three ways to spell a string."""
    if not isinstance(node, dict):
        return None
    if "runs" in node:
        return "".join(run.get("text", "") for run in node["runs"]) or None
    return node.get("simpleText") or node.get("content") or None


def number(value: str | None) -> int | None:
    """'1,234 views' -> 1234, '2.4M' -> 2400000, 'No views' -> 0."""
    if not value:
        return None
    if value.lower().startswith("no "):
        return 0
    match = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*([KMB]\b)?", value)
    if not match:
        return None
    scale = {None: 1, "K": 10**3, "M": 10**6, "B": 10**9}[match[2]]
    return round(float(match[1].replace(",", "")) * scale)


def seconds(clock: str | None) -> int | None:
    """'1:15:09' -> 4509. Badges such as LIVE are not durations."""
    if not clock or not re.fullmatch(r"\d+(:\d\d){1,2}", clock):
        return None
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part)
    return total


def iso_date(value: str | None, now: datetime | None = None) -> str | None:
    """'Streamed live on Jul 12, 2022' -> '2022-07-12'; 'Streamed live 8 hours ago' counts from now."""
    value = value or ""
    if match := re.search(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{4})", value):
        return datetime.strptime(match[0], "%b %d, %Y").date().isoformat()
    if match := re.search(r"(\d+) (second|minute|hour|day)s? ago", value):
        age = timedelta(**{match[2] + "s": int(match[1])})
        return ((now or datetime.now(timezone.utc)) - age).date().isoformat()
    return None


# --- playlist pages ---------------------------------------------------------


def playlist_error(page: dict) -> str | None:
    for alert in find_all(page.get("alerts"), "alertRenderer"):
        if alert.get("type") == "ERROR":
            return text(alert.get("text"))
    return None


def playlist_header(page: dict) -> tuple[str | None, str | None, int | None]:
    """Title, owner and the number of videos YouTube says there are."""
    title = find(page.get("metadata"), "title")
    owner = text(find(find(page.get("sidebar"), "videoOwnerRenderer"), "title"))
    count = None
    for stat in find(page.get("sidebar"), "stats", default=[]):
        value = text(stat) or ""
        if re.search(r"\bvideos?$", value):
            count = number(value)
    return title, owner, count


def playlist_items(page: dict) -> tuple[list[Video], str | None]:
    """The entries on one page (position not set) and the token of the next page."""
    videos, token = [], None
    for siblings in _lists(page.get("onResponseReceivedActions") or page.get("contents")):
        found = [video for item in siblings if (video := _entry(item))]
        videos += found
        if found:
            # The page has a second token, for recommended playlists. Ours sits right after the videos.
            token = find(siblings[-1], "token")
    return videos, token


def _lists(node) -> Iterator[list]:
    if isinstance(node, list):
        yield node
    for child in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from _lists(child)


def _entry(item) -> Video | None:
    if not isinstance(item, dict):
        return None
    item = item.get("richItemRenderer", {}).get("content", item)
    if short := item.get("shortsLockupViewModel"):
        return _short(short)
    lockup = item.get("lockupViewModel", {})
    return _lockup(lockup) if lockup.get("contentType") == "LOCKUP_CONTENT_TYPE_VIDEO" else None


def _lockup(item: dict) -> Video:
    meta = item.get("metadata", {}).get("lockupMetadataViewModel", {})
    video = Video(0, item["contentId"], title=text(meta.get("title")))
    rows = find(meta.get("metadata"), "metadataRows", default=[])
    # The first row names the owner only when there is a second one with the views; a playlist
    # whose videos are all its owner's has just the views.
    if video.title and len(rows) > 1:
        owner = find(rows[0], "text", default={})
        video.channel = text(owner)
        video.channel_id = find(owner, "browseId")
    for badge in find_all(item.get("contentImage"), "thumbnailBadgeViewModel"):
        video.duration_seconds = video.duration_seconds or seconds(badge.get("text"))
    return video


def _short(item: dict) -> Video:
    return Video(0, find(item, "videoId"), title=text(find(item, "primaryText")))


# --- watch pages ------------------------------------------------------------


def apply_details(video: Video, page: dict) -> None:
    """Fill ``video`` from its watch page."""
    contents = page.get("contents")
    primary = find(contents, "videoPrimaryInfoRenderer")
    if primary is None:
        reason = find(contents, "backgroundPromoRenderer", default={})
        reason = text(reason.get("bodyText")) or text(reason.get("title"))
        if reason or not video.title:
            video.status, video.note = "unavailable", reason
        else:
            video.status, video.note = "failed", "YouTube sent a watch page without the video"
        return

    secondary = find(contents, "videoSecondaryInfoRenderer", default={})
    owner = find(secondary, "videoOwnerRenderer", default={})
    video.title = text(primary.get("title")) or video.title
    video.channel = text(owner.get("title")) or video.channel
    video.channel_id = find(owner, "browseId") or video.channel_id
    video.description = description(secondary.get("attributedDescription"))

    date = text(primary.get("dateText")) or ""
    counter = find(primary, "videoViewCountRenderer", default={})
    count = text(counter.get("viewCount")) or ""
    if date.startswith(("Scheduled", "Premieres")) or count.endswith("waiting"):
        video.status, video.note = "upcoming", date or None
        video.published = None
    elif counter.get("isLive"):
        video.status, video.note = "live", count or None
        video.published = iso_date(date)
    else:
        video.status, video.note = "ok", None
        video.published = iso_date(date)
        video.views = number(count)
    video.likes = _likes(primary)


def _likes(primary: dict) -> int | None:
    button = find(primary, "likeButtonViewModel")
    # Exact, while the visible label is rounded: "like this video along with 246,152 other people"
    for label in find_all(button, "accessibilityText"):
        if match := re.search(r"along with ([\d,]+) other", label):
            return number(match[1])
    # Few likes have no such sentence, but then the label is exact. "Like" means they are hidden.
    label = find(button, "title")
    return int(label) if isinstance(label, str) and label.isdecimal() else None


def comments_token(page: dict) -> str | None:
    """Token of the comment section, or None when comments are off."""
    for section in find_all(page.get("contents"), "itemSectionRenderer"):
        if section.get("sectionIdentifier") == "comment-item-section":
            return find(section, "token")
    return None


def comments(section: dict) -> int | None:
    return number(text(find(section, "commentsHeaderRenderer", default={}).get("countText")))


def description(node: dict | None) -> str | None:
    """The full description, with the links YouTube shortens for display put back."""
    if not node or not node.get("content"):
        return None
    # Offsets count UTF-16 code units, so an emoji is two.
    raw = node["content"].encode("utf-16-le")
    out, end = [], 0
    for run in sorted(node.get("commandRuns", []), key=lambda r: r["startIndex"]):
        start, stop = run["startIndex"] * 2, (run["startIndex"] + run["length"]) * 2
        shown = raw[start:stop].decode("utf-16-le")
        link = _link(shown, run)
        if link and start >= end:
            out += [raw[end:start].decode("utf-16-le"), link]
            end = stop
    out.append(raw[end:].decode("utf-16-le"))
    return "".join(out)


def _link(shown: str, run: dict) -> str | None:
    label = shown.strip()
    # "https://long.example/pa..." or a padded chip: "/ channel", "• Video title".
    # Hashtags and timestamps stay as they are.
    if not label.startswith(("http", "/", "•")):
        return None
    url = find(run, "webCommandMetadata", default={}).get("url")
    if not url:
        return None
    url = urljoin("https://www.youtube.com/", url)
    if urlsplit(url).path == "/redirect":
        url = parse_qs(urlsplit(url).query).get("q", [url])[0]
    return url
