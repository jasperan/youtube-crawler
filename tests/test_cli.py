"""The command, end to end, against a local stand-in for youtube.com."""

import csv
import json
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from youtube_crawler import Blocked, Playlist, YouTubeError, cli, crawler, output, parse
from youtube_crawler.client import NotFound

FIXTURES = Path(__file__).parent / "fixtures"
PLAYLIST = "PLpC8pNAHN_NLqT0TExv76jMTdhpQ72hCO"


def page(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class FakeClient:
    """Serves the recordings. After ``block_after`` watch pages it raises ``error``."""

    def __init__(self, block_after=None, error=None):
        self.block_after, self.error, self.watched = block_after, error or Blocked("too many"), []
        self.pages = {"slbfJtewzvE": page("watch_terminated")}
        self.expected = 4

    def youtube(self, endpoint, **body):
        if endpoint == "navigation/resolve_url":
            if "@nobody" in body["url"]:
                raise NotFound("404")
            return {"endpoint": {"browseEndpoint": {"browseId": "UCYO_jab_esuFRV4b17AJtAw"}}}
        if endpoint == "browse":
            if "continuation" in body:
                return page("playlist_last")
            if body["browseId"] != "VL" + PLAYLIST:
                return page("missing")
            assert body["params"] == crawler.SHOW_UNAVAILABLE
            text = json.dumps(page("playlist_first")).replace('"450"', f'"{self.expected}"')
            return json.loads(text)
        if "continuation" in body:
            return page("comments")
        if self.block_after is not None and len(self.watched) >= self.block_after:
            raise self.error
        self.watched.append(body["videoId"])
        return self.pages.get(body["videoId"]) or page("watch")

    def dislikes(self, video_id):
        return 7


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(cli, "Client", lambda: client)
    return client


@pytest.mark.parametrize("suffix", ["csv", "json", "jsonl"])
def test_file_round_trip(fake, tmp_path, suffix):
    out = tmp_path / f"out.{suffix}"
    assert cli.main([PLAYLIST, "-o", str(out)]) == 0
    videos = output.load(out, suffix)
    assert [v.position for v in videos] == [1, 2, 3, 4]
    assert [v.status for v in videos] == ["ok", "ok", "unavailable", "ok"]
    assert videos[0].likes > 200_000
    assert "\n" in videos[0].description
    assert list(tmp_path.iterdir()) == [out]


def test_csv_leaves_unknown_values_blank(fake, tmp_path):
    out = tmp_path / "out.csv"
    cli.main([PLAYLIST, "-o", str(out)])
    deleted = list(csv.DictReader(out.open(newline="")))[2]
    assert (deleted["title"], deleted["views"], deleted["likes"]) == ("", "", "")


def test_missing_videos_are_an_error(fake, tmp_path, capsys):
    fake.expected = 450
    assert cli.main([PLAYLIST, "-o", str(tmp_path / "out.csv")]) == 1
    assert "YouTube counts 450 videos but lists only 4" in capsys.readouterr().err


def test_comment_counts_are_exact(fake, capsys):
    cli.main([PLAYLIST, "--limit", "1", "-f", "jsonl"])
    assert json.loads(capsys.readouterr().out)["comments"] == 4105


def test_limit_does_not_list_more_pages_than_needed(fake, capsys):
    assert cli.main([PLAYLIST, "--limit", "2", "-f", "jsonl"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == len(fake.watched) == 2


def test_an_odd_page_fails_one_video_not_the_crawl(fake, tmp_path, capsys):
    fake.pages["2EIEH17FFwg"] = {"contents": {"videoPrimaryInfoRenderer": {"title": {"runs": 3}}}}
    out = tmp_path / "out.csv"
    assert cli.main([PLAYLIST, "-o", str(out)]) == 1
    assert (
        "failed: https://www.youtube.com/watch?v=2EIEH17FFwg (unexpected page format"
        in capsys.readouterr().err
    )
    assert [v.status for v in output.load(out, "csv")] == ["failed", "ok", "unavailable", "ok"]


@pytest.mark.parametrize(("error", "code"), [(Blocked("too many"), 1), (KeyboardInterrupt(), 130)])
def test_interrupted_crawl_is_saved_and_resumed(fake, tmp_path, capsys, error, code):
    out = tmp_path / "out.csv"
    fake.block_after, fake.error = 2, error
    assert cli.main([PLAYLIST, "-o", str(out), "--workers", "1"]) == code
    assert "--resume" in capsys.readouterr().err
    assert [v.status for v in output.load(out, "csv")] == ["ok", "ok", "listed", "listed"]
    fake.block_after = None
    fake.watched.clear()
    assert cli.main([PLAYLIST, "-o", str(out), "--resume"]) == 0
    assert len(fake.watched) == 2
    assert [v.status for v in output.load(out, "csv")] == ["ok", "ok", "unavailable", "ok"]


def test_resume_fetches_again_when_dislikes_are_now_wanted(fake, tmp_path):
    out = tmp_path / "out.jsonl"
    cli.main([PLAYLIST, "-o", str(out)])
    cli.main([PLAYLIST, "-o", str(out), "--resume", "--dislikes"])
    assert [v.dislikes_estimate for v in output.load(out, "jsonl")] == [7, 7, None, 7]


def rewrite(path, **changes):
    """Change every row of a saved file, to tell old rows from freshly fetched ones."""
    videos = [replace(v, **changes) if v.status == "ok" else v for v in output.load(path, "jsonl")]
    path.write_text(output.render(Playlist(PLAYLIST, videos=videos), "jsonl"))


@pytest.mark.parametrize("how", ["interrupt", "list-only"])
def test_a_rerun_never_loses_finished_details(fake, tmp_path, how):
    out = tmp_path / "out.jsonl"
    cli.main([PLAYLIST, "-o", str(out)])
    rewrite(out, likes=1)
    fake.watched.clear()
    fake.block_after, fake.error = 1, KeyboardInterrupt()
    cli.main([PLAYLIST, "-o", str(out), "--workers", "1", *(["--list-only"] if how == "list-only" else [])])
    videos = output.load(out, "jsonl")
    assert [v.status for v in videos] == ["ok", "ok", "unavailable", "ok"]
    assert [v.likes == 1 for v in videos] == [how == "list-only", True, False, True]


def test_a_video_deleted_since_the_last_crawl_keeps_its_details(fake, tmp_path):
    out = tmp_path / "out.jsonl"
    cli.main([PLAYLIST, "-o", str(out)])
    fake.pages["2EIEH17FFwg"] = page("watch_terminated")
    cli.main([PLAYLIST, "-o", str(out)])
    first = output.load(out, "jsonl")[0]
    assert first.status == "unavailable" and "terminated" in first.note
    assert first.title and first.likes and first.description


def test_resume_keeps_the_position_of_a_video_that_is_listed_twice(fake, tmp_path, monkeypatch):
    first = page("playlist_first")
    items = next(
        v
        for v in parse._lists(first["contents"])
        if any("lockupViewModel" in i for i in v if isinstance(i, dict))
    )
    items[1] = items[0]
    real = fake.youtube
    monkeypatch.setattr(
        fake, "youtube", lambda e, **b: first if e == "browse" and "browseId" in b else real(e, **b)
    )
    fake.expected = None
    out = tmp_path / "out.jsonl"
    for extra in ([], ["--resume"]):
        cli.main([PLAYLIST, "-o", str(out), *extra])
        assert [v.position for v in output.load(out, "jsonl")] == [1, 2, 3, 4]


def test_unfinished_crawl_is_saved_on_the_way(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "SAVE_EVERY", -1)
    out = tmp_path / "out.csv"
    real = fake.youtube

    def wait_for_the_first_save(endpoint, **body):
        deadline = time.monotonic() + 10
        while len(fake.watched) == 1 and body.get("videoId") and not out.exists():
            assert time.monotonic() < deadline, "nothing saved after the first video"
            time.sleep(0.01)
        return real(endpoint, **body)

    monkeypatch.setattr(fake, "youtube", wait_for_the_first_save)
    assert cli.main([PLAYLIST, "-o", str(out), "--workers", "1"]) == 0


@pytest.mark.parametrize(
    ("name", "content"),
    [("a.csv", "name,age\nana,3\n"), ("a.json", "[]"), ("b.json", "{"), ("a.jsonl", "3\n")],
)
def test_resume_refuses_a_foreign_file(fake, tmp_path, capsys, name, content):
    out = tmp_path / name
    out.write_text(content)
    assert cli.main([PLAYLIST, "-o", str(out), "--resume"]) == 1
    assert "cannot resume" in capsys.readouterr().err
    assert out.read_text() == content


def test_resume_refuses_the_file_of_another_playlist(fake, tmp_path, capsys):
    out = tmp_path / "out.jsonl"
    cli.main([PLAYLIST, "-o", str(out)])
    out.write_text(before := out.read_text().replace('"id": "', '"id": "x'))
    assert cli.main([PLAYLIST, "-o", str(out), "--resume"]) == 1
    assert "another playlist" in capsys.readouterr().err
    assert out.read_text() == before


def test_unwritable_output_is_noticed_before_crawling(fake, tmp_path, capsys):
    (tmp_path / "dir.csv").mkdir()
    assert cli.main([PLAYLIST, "-o", str(tmp_path / "dir.csv")]) == 1
    assert "cannot write" in capsys.readouterr().err
    assert fake.watched == []


def test_save_keeps_the_symlink_and_the_mode(tmp_path):
    real, link = tmp_path / "real.csv", tmp_path / "link.csv"
    real.touch(0o640)
    link.symlink_to(real)
    output.save(link, "x")
    assert link.is_symlink() and real.read_text() == "x" and real.stat().st_mode & 0o777 == 0o640


def test_dislikes_service_down_does_not_stop_the_crawl(fake, tmp_path, monkeypatch, capsys):
    def down(video_id):
        raise Blocked("no")

    monkeypatch.setattr(fake, "dislikes", down)
    out = tmp_path / "out.csv"
    assert cli.main([PLAYLIST, "-o", str(out), "--dislikes"]) == 0
    assert "dislike estimates are missing" in capsys.readouterr().err
    assert output.load(out, "csv")[0].views


def test_blocked_comment_count_is_fetched_again_on_resume(fake, tmp_path, monkeypatch):
    real = fake.youtube

    def blocked(endpoint, **body):
        if endpoint == "next" and "continuation" in body:
            raise Blocked("no")
        return real(endpoint, **body)

    out = tmp_path / "out.csv"
    monkeypatch.setattr(fake, "youtube", blocked)
    assert cli.main([PLAYLIST, "-o", str(out)]) == 1
    assert "ok" not in [v.status for v in output.load(out, "csv")]
    monkeypatch.setattr(fake, "youtube", real)
    assert cli.main([PLAYLIST, "-o", str(out), "--resume"]) == 0
    assert output.load(out, "csv")[0].comments == 4105


def test_list_only_asks_for_no_watch_pages(fake, capsys):
    assert cli.main([PLAYLIST, "--list-only", "-f", "jsonl"]) == 0
    assert fake.watched == []
    assert json.loads(capsys.readouterr().out.splitlines()[0])["status"] == "listed"


def test_format_change_is_an_error_not_an_empty_file(fake, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fake, "youtube", lambda endpoint, **body: {"contents": {"renamedByYouTube": []}})
    out = tmp_path / "out.csv"
    assert cli.main([PLAYLIST, "-o", str(out)]) == 1
    assert "page format has probably changed" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (PLAYLIST, PLAYLIST),
        (f"https://www.youtube.com/playlist?list={PLAYLIST}", PLAYLIST),
        (f"youtube.com/watch?v=abc&list={PLAYLIST}&index=3", PLAYLIST),
        (f"https://youtu.be/abc?list={PLAYLIST}", PLAYLIST),
        (f"https://music.youtube.com/playlist?list={PLAYLIST}", PLAYLIST),
        (f"https://music.youtube.com/browse/VL{PLAYLIST}", PLAYLIST),
        ("UCYO_jab_esuFRV4b17AJtAw", "UUYO_jab_esuFRV4b17AJtAw"),
        ("https://www.youtube.com/channel/UCYO_jab_esuFRV4b17AJtAw", "UUYO_jab_esuFRV4b17AJtAw"),
        ("@3blue1brown", "UUYO_jab_esuFRV4b17AJtAw"),
        ("https://www.youtube.com/@3blue1brown/videos", "UULFYO_jab_esuFRV4b17AJtAw"),
        ("https://www.youtube.com/@3blue1brown/shorts", "UUSHYO_jab_esuFRV4b17AJtAw"),
        ("https://www.youtube.com/c/3blue1brown/streams", "UULVYO_jab_esuFRV4b17AJtAw"),
    ],
)
def test_targets(target, expected):
    assert crawler.playlist_id(target, FakeClient()) == expected


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("https://www.youtube.com/watch?v=fNk_zzaMoSs", "no playlist in it"),
        ("https://youtu.be/fNk_zzaMoSs", "no playlist in it"),
        ("https://vimeo.com/1", "not a YouTube"),
        ("https://notyoutube.com/playlist?list=PL1", "not a YouTube"),
        ("", "not a YouTube"),
        ("3blue1brown", "write @3blue1brown"),
        ("http://[bad", "not a valid URL"),
        ("https://www.youtube.com/@3blue1brown/playlists", "cannot crawl the playlists tab"),
        ("@nobody", "no such channel"),
    ],
)
def test_bad_targets(target, message):
    with pytest.raises(YouTubeError, match=message):
        crawler.playlist_id(target, FakeClient())


def test_titles_cannot_control_the_terminal(capsys):
    assert output.fit("\x1b[31mred", 20) == " [31mred".ljust(20)
    cli.say("evil\x1b]0;x\x07")
    assert "\x1b" not in capsys.readouterr().err


@pytest.mark.parametrize("columns", [120, 80, 50, 40])
def test_table_fits_the_terminal(fake, monkeypatch, capsys, columns):
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setenv("COLUMNS", str(columns))
    assert cli.main([PLAYLIST]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5
    assert all(output.width(line) <= columns for line in lines)
    assert "246,1" in lines[1] and "[unavailable]" in lines[3]


def test_wide_characters_count_double():
    assert output.width(output.fit("東京の夜景を歩く", 9)) == 9


def test_closed_pipe_is_quiet(tmp_path):
    code = (
        "import sys; from unittest import mock; sys.path.insert(0, 'tests');"
        "from test_cli import FakeClient, PLAYLIST; from youtube_crawler import cli;"
        "mock.patch.object(cli, 'Client', FakeClient).start(); sys.exit(cli.main([PLAYLIST, '-q']))"
    )
    done = subprocess.run(
        ["bash", "-c", '"$0" -c "$1" | true', sys.executable, code], capture_output=True, text=True
    )
    assert done.stderr == ""
