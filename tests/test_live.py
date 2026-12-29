"""Against the real YouTube, to notice when it changes its pages: pytest -m live"""

import pytest

from youtube_crawler import crawl
from youtube_crawler.client import Client
from youtube_crawler.crawler import list_videos

pytestmark = pytest.mark.live


def test_every_field_of_a_stable_playlist():
    playlist = crawl("PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab")
    assert len(playlist.videos) == playlist.expected
    for v in playlist.videos:
        assert v.status == "ok", v
        assert v.title and v.published and v.duration_seconds and v.description and v.channel_id, v
        assert v.views > 100_000 and v.likes > 1_000 and v.comments, v


def test_listing_knows_the_channel():
    for v in list_videos("PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab", Client()).videos:
        assert v.channel == "3Blue1Brown", v


def test_a_playlist_of_several_pages():
    playlist = list_videos("@3blue1brown", Client())
    assert playlist.expected > 200
    assert len(playlist.videos) == playlist.expected
    assert len({v.id for v in playlist.videos}) == len(playlist.videos)
