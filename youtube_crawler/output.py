"""Write a playlist as a table, CSV, JSON or JSON Lines, and read the last three back."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import unicodedata
from dataclasses import fields
from pathlib import Path

from .models import Playlist, Video

FORMATS = ("csv", "json", "jsonl")
COLUMNS = ["position", "id", "url"] + [f.name for f in fields(Video) if f.name not in ("position", "id")]
_INTEGERS = {f.name for f in fields(Video) if "int" in f.type}


def row(video: Video) -> dict:
    return {name: getattr(video, name) for name in COLUMNS}


def render(playlist: Playlist, fmt: str) -> str:
    rows = [row(v) for v in playlist.videos]
    if fmt == "jsonl":
        return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    if fmt == "json":
        head = {"id": playlist.id, "url": playlist.url, "title": playlist.title, "channel": playlist.channel}
        return json.dumps({**head, "videos": rows}, ensure_ascii=False, indent=2) + "\n"
    out = io.StringIO()
    writer = csv.DictWriter(out, COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def check_writable(path: Path) -> None:
    """Raise OSError now rather than after a long crawl."""
    if path.is_dir():
        raise IsADirectoryError(f"{path} is a directory")
    if path.exists() and not os.access(path, os.W_OK):
        raise PermissionError(f"{path} is not writable")
    if replaceable(path):
        with tempfile.TemporaryFile(dir=path.resolve().parent):
            pass


def replaceable(path: Path) -> bool:
    return path.is_file() or not path.exists()  # not /dev/stdout or a named pipe


def save(path: Path, content: str) -> None:
    """Replace the file in one step, so a crash never leaves half of it."""
    if not replaceable(path):
        path.write_text(content, encoding="utf-8")
        return
    path = path.resolve()  # keep a symlink a symlink
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(temp, path.stat().st_mode & 0o777 if path.exists() else 0o666 & ~umask)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def load(path: Path, fmt: str) -> list[Video]:
    """Read back a file written by ``render``. Raises ValueError for anything else."""
    names = {f.name for f in fields(Video)}
    try:
        with path.open(encoding="utf-8", newline="") as f:
            if fmt == "csv":
                csv.field_size_limit(10**9)
                rows = [{k: v if v != "" else None for k, v in r.items()} for r in csv.DictReader(f)]
            elif fmt == "json":
                rows = json.load(f)["videos"]
            else:
                rows = [json.loads(line) for line in f]
        return [
            Video(
                **{k: int(v) if k in _INTEGERS and v is not None else v for k, v in r.items() if k in names}
            )
            for r in rows
        ]
    except (LookupError, TypeError, AttributeError, csv.Error) as e:
        raise ValueError(str(e)) from e


# --- terminal ---------------------------------------------------------------


def width(value: str) -> int:
    return sum(
        0
        if unicodedata.combining(c) or unicodedata.category(c) in ("Cf", "Mn")
        else 1 + (unicodedata.east_asian_width(c) in "WF")
        for c in value
    )


def printable(value: str) -> str:
    """Titles are remote text: never let them send escape sequences to the terminal."""
    return "".join(c if c.isprintable() else " " for c in value)


def fit(value: str, size: int) -> str:
    """Cut or pad to exactly ``size`` columns."""
    value = printable(value)
    if width(value) > size:
        while value and width(value) > size - 1:
            value = value[:-1]
        value += "…"
    return value + " " * (size - width(value))


def clock(total: int | None) -> str:
    if total is None:
        return ""
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def table(videos: list[Video], columns: int, details: bool, dislikes: bool) -> str:
    def count(value: int | None) -> str:
        return "" if value is None else f"{value:,}"

    spec = [("#", lambda v: str(v.position)), ("LENGTH", lambda v: clock(v.duration_seconds))]
    if details:
        spec += [
            ("PUBLISHED", lambda v: v.published or ""),
            ("VIEWS", lambda v: count(v.views)),
            ("LIKES", lambda v: count(v.likes)),
        ]
    if dislikes:
        spec.append(("~DISLIKES", lambda v: count(v.dislikes_estimate)))
    cells = [[name for name, _ in spec]] + [[get(v) for _, get in spec] for v in videos]
    sizes = [max(len(r[i]) for r in cells) for i in range(len(spec))]
    # On a narrow terminal give up length, then date, so that lines do not wrap.
    while columns - sum(sizes) - 2 * len(sizes) < 20 and len(sizes) > 2:
        del sizes[1]
        for r in cells:
            del r[1]
    room = max(10, columns - sum(sizes) - 2 * len(sizes))
    titles = ["TITLE"] + [_label(v) for v in videos]
    lines = []
    for title, r in zip(titles, cells, strict=True):
        numbers = [c.rjust(s) for c, s in zip(r, sizes, strict=True)]
        lines.append("  ".join([numbers[0], fit(title, room), *numbers[1:]]).rstrip())
    return "\n".join(lines) + "\n"


def _label(video: Video) -> str:
    if video.status in ("ok", "listed"):
        return video.title or "[unavailable]"
    if video.status in ("live", "upcoming"):
        return f"[{video.note or video.status}] {video.title}"
    return f"[{video.status}] {video.title or video.note or video.id}"
