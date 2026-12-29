"""The command, end to end, against a local stand-in for youtube.com."""

import csv
import json
from pathlib import Path

import pytest

from youtube_crawler import Blocked, YouTubeError, cli, crawler, output
from youtube_crawler.client import NotFound

FIXTURES = Path(__file__).parent / "fixtures"
PLAYLIST = "PLpC8pNAHN_NLqT0TExv76jMTdhpQ72hCO"


def page(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class FakeClient:
    """Serves the recordings. ``block_after`` watch pages it answers like a rate limit."""

    def __init__(self, block_after=None, error=None):
        self.block_after, self.error, self.watched = block_after, error or Blocked("too many"), []

    def youtube(self, endpoint, **body):
        if endpoint == "navigation/resolve_url":
            if "@nobody" in body["url"]:
                raise NotFound("404")
            return {"endpoint": {"browseEndpoint": {"browseId": "UCYO_jab_esuFRV4b17AJtAw"}}}
        if endpoint == "browse":
            if "continuation" in body:
                return page("playlist_last")
            return page("playlist_first" if body["browseId"] == "VL" + PLAYLIST else "missing")
        if "continuation" in body:
            return page("comments")
        if self.block_after is not None and len(self.watched) >= self.block_after:
            raise self.error
        self.watched.append(body["videoId"])
        return page("watch_terminated" if body["videoId"] == "slbfJtewzvE" else "watch")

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


def test_missing_videos_are_reported(fake, tmp_path, capsys):
    cli.main([PLAYLIST, "-o", str(tmp_path / "out.csv")])
    assert "YouTube counts 450 videos but lists only 4" in capsys.readouterr().err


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


def test_resume_refuses_a_foreign_file(fake, tmp_path, capsys):
    out = tmp_path / "out.csv"
    out.write_text("name,age\nana,3\n")
    assert cli.main([PLAYLIST, "-o", str(out), "--resume"]) == 1
    assert "cannot resume" in capsys.readouterr().err
    assert out.read_text() == "name,age\nana,3\n"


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
        ("@nobody", "no such channel"),
    ],
)
def test_bad_targets(target, message):
    with pytest.raises(YouTubeError, match=message):
        crawler.playlist_id(target, FakeClient())


def test_table_neutralises_control_characters_and_fits():
    assert output.fit("\x1b[31mred", 20) == " [31mred".ljust(20)
    assert output.width(output.fit("東京の夜景を歩く", 9)) == 9
