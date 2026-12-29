from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from collections import Counter
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path

from . import output
from .client import Client, YouTubeError
from .crawler import NO_REASON, fetch_details, list_videos
from .models import Playlist, Video

SAVE_EVERY = 30  # seconds between saves of an unfinished crawl

EPILOG = """\
examples:
  youtube-crawler "https://www.youtube.com/playlist?list=PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab"
  youtube-crawler @3blue1brown -o videos.csv
  youtube-crawler https://www.youtube.com/@3blue1brown/shorts -o shorts.json
  youtube-crawler PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab | jq -r .title

exit status: 0 complete, 1 failed or incomplete, 2 wrong usage, 130 interrupted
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
    print(output.printable(message), file=sys.stderr, flush=True)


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
        if args.resume and args.limit:
            p.error("--resume and --limit do not go together: it would drop the rest of FILE")
        if not args.output.parent.is_dir():
            p.error(f"no such directory: {args.output.parent}")
    elif args.resume:
        p.error("--resume needs -o FILE")
    elif not fmt and not sys.stdout.isatty():
        fmt = "jsonl"
    try:
        if args.output:
            output.check_writable(args.output)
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
    except OSError as e:
        say(f"error: cannot write the output: {e}")
        return 1


def run(args: argparse.Namespace, fmt: str | None) -> int:
    client = Client()
    old = previous(args, fmt)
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
    if args.resume:
        if old and not any(v.id in old for v in playlist.videos):
            raise YouTubeError(f"cannot resume, {args.output} has the videos of another playlist")
        playlist.videos = [reuse(v, old.get(v.id), args.dislikes) for v in playlist.videos]
    todo = [v for v in playlist.videos if v.status == "listed"]
    if not args.quiet:
        reused = len(playlist.videos) - len(todo)
        say(f"{playlist.title} ({len(playlist.videos)} videos{f', {reused} already done' if reused else ''})")

    status, problem = 0, None
    if not args.list_only:
        progress = Progress(len(todo), args.quiet)
        saved = time.monotonic()
        checkpoints = args.output and output.replaceable(args.output)
        try:
            for _ in fetch_details(todo, client, dislikes=args.dislikes, workers=args.workers):
                progress.step()
                if checkpoints and time.monotonic() - saved > SAVE_EVERY:
                    output.save(args.output, output.render(merged(playlist, old), fmt))
                    saved = time.monotonic()
        except YouTubeError as e:
            status, problem = 1, f"error: {e}"
        except KeyboardInterrupt:
            status, problem = 130, "interrupted"
        finally:
            progress.clear()

    if args.output:
        result = merged(playlist, old)
        output.save(args.output, output.render(result, fmt))
        if problem and any(v.status == "listed" for v in result.videos):
            problem += "; run the same command with --resume to continue"
    else:
        columns = shutil.get_terminal_size().columns
        sys.stdout.write(
            output.render(playlist, fmt)
            if fmt
            else output.table(playlist.videos, columns, not args.list_only, args.dislikes)
        )
        sys.stdout.flush()
    return max(status, report(playlist, args, problem))


def previous(args: argparse.Namespace, fmt: str) -> dict[str, Video]:
    """The videos with details in the output file, from an earlier crawl."""
    if not args.output or not args.output.is_file() or not args.output.stat().st_size:
        return {}
    try:
        videos = output.load(args.output, fmt)
        if not videos and args.resume:
            raise ValueError("no videos in it")
    except ValueError as e:
        if args.resume:
            raise YouTubeError(f"cannot resume, {args.output} is not a file this program wrote ({e})") from e
        return {}
    return {v.id: v for v in videos if v.status in ("ok", "live", "unavailable")}


def reuse(video: Video, old: Video | None, dislikes: bool) -> Video:
    """With --resume: the finished row, unless something about it is missing or has changed."""
    if not old or old.status != "ok" or not video.title or (dislikes and old.dislikes_estimate is None):
        return video
    return replace(old, position=video.position)


def merged(playlist: Playlist, old: dict[str, Video]) -> Playlist:
    """What to write: never let an unfinished or deleted video erase the details it had in the file."""
    videos = []
    for video in playlist.videos:
        before = old.get(video.id)
        if before and video.status in ("listed", "failed"):
            video = replace(before, position=video.position)
        elif before and video.status == "unavailable":
            # YouTube sends the reason only now and then, so one that is known stays.
            note = before.note if before.status == video.status and video.note == NO_REASON else video.note
            video = replace(before, position=video.position, status=video.status, note=note)
        videos.append(video)
    return replace(playlist, videos=videos)


def report(playlist: Playlist, args: argparse.Namespace, problem: str | None) -> int:
    """Say what is missing. Returns 1 when the result is incomplete."""
    videos = playlist.videos
    count = Counter(v.status for v in videos)
    where = f" -> {args.output}" if args.output else ""
    for video in [v for v in videos if v.status == "failed"][:5]:
        say(f"failed: {video.url} ({video.note})")
    short = not args.limit and playlist.expected is not None and playlist.expected > len(videos)
    if short:
        say(f"error: YouTube counts {playlist.expected} videos but lists only {len(videos)}")
    if args.dislikes and any(v.status == "ok" and v.dislikes_estimate is None for v in videos):
        say("warning: some dislike estimates are missing, returnyoutubedislike.com did not have or send them")
    if problem:
        say(problem)
        say(f"{len(videos) - count['listed']} of {len(videos)} videos done{where}")
    elif not args.quiet:
        parts = [f"{len(videos)} videos"]
        parts += [f"{count[s]} {s}" for s in ("live", "upcoming", "unavailable", "failed") if count[s]]
        if where or len(parts) > 1:  # else the heading said it all
            say(", ".join(parts) + where)
    return 1 if count["failed"] or short else 0
