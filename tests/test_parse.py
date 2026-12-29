"""Parsing against trimmed recordings of real YouTube answers (December 2026)."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from youtube_crawler import parse
from youtube_crawler.models import Video

FIXTURES = Path(__file__).parent / "fixtures"


def page(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def watch(name, title="listed title"):
    video = Video(1, "x", title=title)
    parse.apply_details(video, page(name))
    return video


def test_playlist_page_lists_videos_and_deleted_ones():
    first, _, deleted = parse.playlist_items(page("playlist_first"))[0]
    assert (first.id, first.title) == ("2EIEH17FFwg", "Yoav - Adore Adore (official music video)")
    assert (first.channel, first.channel_id) == ("Yoavmusic", "UCebWxtmbbNk7hKuwOatIDsg")
    assert first.duration_seconds == 5 * 60 + 37
    assert (deleted.id, deleted.title, deleted.channel) == ("slbfJtewzvE", None, None)
    assert parse.playlist_header(page("playlist_first")) == ("asd", "NachoCTA", 450)


def test_next_page_token_is_the_one_of_the_video_list():
    # The page also carries a token for "recommended playlists"; following it loses most of the videos.
    source = page("playlist_first")
    tokens = list(parse.find_all(source["contents"], "token"))
    assert len(set(tokens)) == 2
    assert parse.playlist_items(source)[1] == tokens[0]
    videos, token = parse.playlist_items(page("playlist_last"))
    assert videos
    assert token is None


def test_shorts_page():
    videos, _ = parse.playlist_items(page("shorts"))
    assert (videos[0].id, videos[0].title) == ("FRxrnyYaNuc", "16 ants on a circle")


def test_playlist_error():
    assert parse.playlist_error(page("missing")) == "The playlist does not exist."
    assert parse.playlist_error(page("playlist_first")) is None


def test_watch_page():
    video = watch("watch")
    assert video.status == "ok"
    assert video.title == "Vectors | Chapter 1, Essence of linear algebra"
    assert (video.channel, video.channel_id) == ("3Blue1Brown", "UCYO_jab_esuFRV4b17AJtAw")
    assert video.published == "2016-08-05"
    assert video.views > 13_000_000
    assert video.likes % 1000  # the exact count, not the "246K" on the button
    assert parse.comments_token(page("watch"))
    assert parse.comments(page("comments")) == 4105


def test_shortened_links_in_descriptions_are_restored():
    text = watch("watch").description
    assert "https://vincerubinetti.bandcamp.com/track/grants-etude\n" in text
    assert "projects: https://www.patreon.com/3blue1brown" in text
    assert "/redirect" not in text and "/t..." not in text


def test_link_offsets_count_emoji_twice():
    link = {"webCommandMetadata": {"url": "/watch?v=abc"}}
    node = {
        "content": "🎵🎵 see \xa0•\xa0Song\xa0 #tag 0:10",
        "commandRuns": [
            {"startIndex": 9, "length": 8, "x": link},
            {"startIndex": 18, "length": 4, "x": {"webCommandMetadata": {"url": "/hashtag/tag"}}},
        ],
    }
    assert parse.description(node) == "🎵🎵 see https://www.youtube.com/watch?v=abc #tag 0:10"


def test_live_and_upcoming_have_no_view_count():
    live = watch("watch_live")
    assert (live.status, live.published, live.views) == ("live", "2026-11-03", None)
    assert live.note.endswith("watching now")
    upcoming = watch("watch_upcoming")
    assert (upcoming.status, upcoming.published, upcoming.views) == ("upcoming", None, None)
    assert upcoming.note == "Scheduled for Jan 20, 2027"


def test_hidden_likes_are_none_and_no_likes_are_zero():
    source = page("watch_no_likes")
    assert watch("watch_no_likes").likes is None
    button = parse.find(source, "likeButtonViewModel")
    parse.find(button, "buttonViewModel")["title"] = "0"
    video = Video(1, "x")
    parse.apply_details(video, source)
    assert video.likes == 0


def test_view_count_is_not_taken_for_the_channel():
    # When all videos are the playlist owner's, YouTube leaves the channel row out.
    source = page("playlist_first")
    for rows in parse.find_all(source["contents"], "metadataRows"):
        del rows[:-1]
    assert parse.playlist_items(source)[0][0].channel is None


def test_video_streamed_hours_ago_has_a_date():
    assert watch("watch_hours_ago").published


def test_social_link_chips_become_urls():
    assert "https://www.instagram.com/p/CuChqFXs08M/" in watch("watch_chips").description


def test_unavailable_videos_keep_the_reason():
    video = watch("watch_terminated", title=None)
    assert video.status == "unavailable"
    assert "account associated with this video has been terminated" in video.note
    assert watch("watch_gone", title=None).status == "unavailable"


def test_empty_watch_page_of_a_listed_video_is_a_failure_not_a_deletion():
    assert watch("watch_gone").status == "failed"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1,234 views", 1234),
        ("2.4M", 2_400_000),
        ("4.1K", 4100),
        ("No views", 0),
        ("7", 7),
        ("", None),
        ("x", None),
    ],
)
def test_number(value, expected):
    assert parse.number(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0:47", 47), ("1:15:09", 4509), ("10:00:00", 36000), ("LIVE", None), (None, None)],
)
def test_seconds(value, expected):
    assert parse.seconds(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Premiered Jul 2, 2022", "2022-07-02"),
        ("Streamed live 8 hours ago", "2026-12-28"),
        ("20 minutes ago", "2026-12-29"),
        ("", None),
    ],
)
def test_iso_date(value, expected):
    assert parse.iso_date(value, datetime(2026, 12, 29, 5, tzinfo=timezone.utc)) == expected
