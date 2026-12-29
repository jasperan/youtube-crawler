from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from . import output
from .client import Client, YouTubeError
from .crawler import fetch_details, list_videos
from .models import Playlist, Video

EPILOG = """\
examples:
  youtube-crawler "https://www.youtube.com/playlist?list=PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab"
  youtube-crawler @3blue1brown -o videos.csv
  youtube-crawler https://www.youtube.com/@3blue1brown/shorts -o shorts.json
  youtube-crawler PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab | jq -r .title

exit status: 0 done, 1 failed or stopped early, 2 wrong usage, 130 interrupted
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="youtube-crawler",
        description="Turn a YouTube playlist or channel into a dataset. No API key, login or browser.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("target", help="playlist or channel: URL, ID or @handle (put URLs in quotes)")
    p.add_argument("-o", "--output", type=Path, metavar="FILE", help="write to FILE (.csv, .json or .jsonl)")
    p.add_argument(
        "-f",
        "--format",
        choices=output.FORMATS,
        help="output format; default: from the FILE name, else a table on a terminal, jsonl in a pipe",
    )
    p.add_argument(
        "--list-only", action="store_true", help="skip dates, counts and descriptions (much faster)"
    )
    p.add_argument(
        "--dislikes",
        action="store_true",
        help="add estimates from returnyoutubedislike.com (sends it the video IDs; 100 a minute)",
    )
    p.add_argument(
        "--resume", action="store_true", help="keep the finished videos in FILE, fetch only the rest"
    )
    p.add_argument("--limit", type=positive, metavar="N", help="only the first N videos")
    p.add_argument("--workers", type=positive, default=4, metavar="N", help="parallel requests (default: 4)")
    p.add_argument("-q", "--quiet", action="store_true", help="only print errors")
    p.add_argument("--version", action="version", version=f"%(prog)s {version('youtube-crawler')}")
    return p


def positive(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a positive number")
    return int(value)


def say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


class Progress:
    """A single self-erasing line on stderr; silent when stderr is not a terminal."""

    def __init__(self, total: int, quiet: bool):
        self.total, self.done, self.start = total, 0, time.monotonic()
        self.on = sys.stderr.isatty() and not quiet

    def show(self, message: str) -> None:
        if self.on:
            sys.stderr.write(f"\r\033[K{message}")
            sys.stderr.flush()

    def step(self) -> None:
        self.done += 1
        left = (time.monotonic() - self.start) / self.done * (self.total - self.done)
        self.show(f"{self.done}/{self.total} videos, {output.clock(round(left))} left")

    def clear(self) -> None:
        if self.on:
            sys.stderr.write("\r\033[K")


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    fmt = args.format
    if args.output:
        suffix = args.output.suffix.lower().lstrip(".")
        fmt = fmt or (suffix if suffix in output.FORMATS else None)
        if not fmt:
            p.error("FILE must end in .csv, .json or .jsonl, or add --format")
        if not args.output.parent.is_dir():
            p.error(f"no such directory: {args.output.parent}")
    elif args.resume:
        p.error("--resume needs -o FILE")
    elif not fmt and not sys.stdout.isatty():
        fmt = "jsonl"
    try:
        return run(args, fmt)
    except YouTubeError as e:
        say(f"error: {e}")
        return 1
    except KeyboardInterrupt:
        say("interrupted")
        return 130
    except BrokenPipeError:  # e.g. `| head`
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1


def run(args: argparse.Namespace, fmt: str | None) -> int:
    client = Client()
    done = previous(args.output, fmt, args.dislikes) if args.resume else {}
    listing = Progress(0, args.quiet)
    try:
        playlist = list_videos(
            args.target,
            client,
            limit=args.limit,
            on_page=lambda p: listing.show(f"listing {len(p.videos)}/{p.expected or '?'} videos"),
        )
    finally:
        listing.clear()
    for i, video in enumerate(playlist.videos):
        if old := done.get(video.id):
            old.position = video.position
            playlist.videos[i] = old
    todo = [v for v in playlist.videos if v.status == "listed"]
    if not args.quiet:
        reused = len(playlist.videos) - len(todo)
        say(f"{playlist.title} ({len(playlist.videos)} videos{f', {reused} already done' if reused else ''})")

    status, problem = 0, None
    if not args.list_only:
        progress = Progress(len(todo), args.quiet)
        try:
            for _ in fetch_details(todo, client, dislikes=args.dislikes, workers=args.workers):
                progress.step()
        except YouTubeError as e:
            status, problem = 1, f"error: {e}"
        except KeyboardInterrupt:
            status, problem = 130, "interrupted"
        finally:
            progress.clear()

    if fmt:
        content = output.render(playlist, fmt)
    else:
        content = output.table(
            playlist.videos, shutil.get_terminal_size().columns, not args.list_only, args.dislikes
        )
    if args.output:
        output.save(args.output, content)
    else:
        sys.stdout.write(content)
        sys.stdout.flush()
    return max(status, report(playlist, args, problem))


def previous(path: Path, fmt: str, dislikes: bool) -> dict[str, Video]:
    if not path.exists():
        return {}
    try:
        videos = output.load(path, fmt)
    except (ValueError, KeyError) as e:
        raise YouTubeError(f"cannot resume, {path} is not a file this program wrote ({e})") from e
    return {v.id: v for v in videos if v.status == "ok" and not (dislikes and v.dislikes_estimate is None)}


def report(playlist: Playlist, args: argparse.Namespace, problem: str | None) -> int:
    """Say what is missing. Returns 1 when the result is incomplete."""
    videos = playlist.videos
    count = Counter(v.status for v in videos)
    where = f" -> {args.output}" if args.output else ""
    for video in [v for v in videos if v.status == "failed"][:5]:
        say(f"failed: {video.url} ({video.note})")
    if playlist.expected is not None and not args.limit and playlist.expected > len(videos):
        say(f"warning: YouTube counts {playlist.expected} videos but lists only {len(videos)}")
    if problem:
        say(problem)
        say(f"{len(videos) - count['listed']} of {len(videos)} videos done{where}")
        if args.output:
            say("run the same command with --resume to continue")
    elif not args.quiet:
        parts = [f"{len(videos)} videos"]
        parts += [f"{count[s]} {s}" for s in ("live", "upcoming", "unavailable", "failed") if count[s]]
        if where or len(parts) > 1:  # else the heading said it all
            say(", ".join(parts) + where)
    return 1 if count["failed"] else 0
