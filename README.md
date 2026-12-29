# youtube-crawler

Turns a YouTube playlist or channel into a CSV or JSON dataset: title, URL, full description, date, length, views,
likes and comment count of every video. No API key, no login, no browser.

```console
$ youtube-crawler "https://www.youtube.com/playlist?list=PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab"
[Klisting 16/16 videos
[KEssence of linear algebra (16 videos)

[K1/16 videos, 0:12 left
[K2/16 videos, 0:06 left
[K3/16 videos, 0:04 left
[K4/16 videos, 0:03 left
[K5/16 videos, 0:03 left
[K6/16 videos, 0:02 left
[K7/16 videos, 0:02 left
[K8/16 videos, 0:02 left
[K9/16 videos, 0:02 left
[K10/16 videos, 0:01 left
[K11/16 videos, 0:01 left
[K12/16 videos, 0:01 left
[K13/16 videos, 0:01 left
[K14/16 videos, 0:00 left
[K15/16 videos, 0:00 left
[K16/16 videos, 0:00 left
[K #  TITLE                                                    LENGTH   PUBLISHED       VIEWS    LIKES
 1  Vectors | Chapter 1, Essence of linear algebra             9:52  2016-08-05  13,553,773  246,153
 2  Linear combinations, span, and basis vectors | Chapter…    9:59  2016-08-06   7,803,070  149,310
 3  Linear transformations and matrices | Chapter 3, Essen…   10:59  2016-08-07   7,514,620  155,016
 4  Matrix multiplication as composition | Chapter 4, Esse…   10:04  2016-08-08   4,598,126   93,424
 5  Three-dimensional linear transformations | Chapter 5, …    4:46  2016-08-09   2,810,943   49,686
 6  The determinant | Chapter 6, Essence of linear algebra    10:03  2016-08-10   5,114,821  110,415
 7  Inverse matrices, column space and null space | Chapte…   12:09  2016-08-15   4,040,079   81,827
 8  Nonsquare matrices as transformations between dimensio…    4:27  2016-08-16   2,121,712   38,732
 9  Dot products and duality | Chapter 9, Essence of linea…   14:12  2016-08-24   3,523,235   65,299
10  Cross products | Chapter 10, Essence of linear algebra     8:54  2016-08-31   2,524,148   44,251
11  Cross products in the light of linear transformations …   13:10  2016-08-31   1,654,848   29,658
12  Cramer's rule, explained geometrically | Chapter 12, E…   12:12  2019-03-16   1,611,289   33,504
13  Change of basis | Chapter 13, Essence of linear algebra   12:51  2016-09-11   2,654,548   49,785
14  Eigenvectors and eigenvalues | Chapter 14, Essence of …   17:16  2016-09-15   6,632,948  127,019
15  A quick trick for computing eigenvalues | Chapter 15, …   13:13  2021-05-07   1,403,705   35,994
16  Abstract vector spaces | Chapter 16, Essence of linear…   16:46  2016-09-24   1,877,030   63,503
```

It is for people who want the data behind a playlist, to analyse a channel, archive a list or find out which videos
disappeared from it. It does not download video or audio; [yt-dlp](https://github.com/yt-dlp/yt-dlp) does that.

## Install

With [uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/jasperan/youtube-crawler
```

Or `pip install git+https://github.com/jasperan/youtube-crawler`. Python 3.10 or later, no other dependencies.
The `youtube-crawler` package on PyPI is an unrelated project.

## Use

Save a playlist. The file name decides the format: `.csv`, `.json` or `.jsonl`.

```sh
youtube-crawler "https://www.youtube.com/playlist?list=PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab" -o algebra.csv
```

Save a channel, or only one of its tabs:

```sh
youtube-crawler @3blue1brown -o all.csv
youtube-crawler https://www.youtube.com/@3blue1brown/videos -o videos.csv
youtube-crawler https://www.youtube.com/@3blue1brown/shorts -o shorts.csv
```

Continue a crawl that was interrupted, or add the videos that are new since the last time. Finished videos are kept as
they are, so run without `--resume` to refresh the counts.

```sh
youtube-crawler @3blue1brown -o all.csv --resume
```

In a pipe the output is one JSON object per line. The three most liked videos of the playlist:

```console
$ youtube-crawler PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab -q | jq -r '[.likes, .title] | @tsv' | sort -rn | head -3
246153	Vectors | Chapter 1, Essence of linear algebra
155016	Linear transformations and matrices | Chapter 3, Essence of linear algebra
149310	Linear combinations, span, and basis vectors | Chapter 2, Essence of linear algebra
```

| Option | |
|---|---|
| `-o FILE`, `-f FORMAT` | Write to a file; choose `csv`, `json` or `jsonl` yourself |
| `--list-only` | Titles, channels and lengths only. One request per 100 videos instead of one or two per video |
| `--dislikes` | Add estimated dislikes, see below |
| `--resume` | Keep the finished videos in the file and fetch the rest |
| `--limit N` | Only the first N videos |
| `--workers N` | Parallel requests, 4 by default |
| `-q` | Print errors only |

From Python:

```python
from youtube_crawler import crawl

playlist = crawl("PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab")
for video in playlist.videos:
    print(video.published, video.likes, video.title)
```

## What you get

| Column | |
|---|---|
| `position`, `id`, `url` | Place in the playlist, starting at 1, and the video |
| `title`, `channel`, `channel_id` | |
| `published` | Date, `YYYY-MM-DD` |
| `duration_seconds` | |
| `views`, `likes`, `comments` | Exact counts, also where the site shows "246K" |
| `dislikes_estimate` | Only with `--dislikes` |
| `status` | `ok`, `live`, `upcoming`, `unavailable`, `failed`, or `listed` when no details were fetched |
| `note` | Why a video is unavailable or failed, how many are watching a live one, when an upcoming one starts |
| `description` | In full, with the links that YouTube shortens for display (`https://example.com/pa...`) restored |

An empty value means YouTube does not show it, for example when the owner hides the likes or turns comments off. It never
stands for zero.

**Deleted and private videos are included** with status `unavailable` and the reason YouTube gives. This is a real
450-video music playlist from 2019, which has lost 45 of them:

```console
$ youtube-crawler PLpC8pNAHN_NLqT0TExv76jMTdhpQ72hCO -q | jq -r 'select(.status == "unavailable") | .note' | sort | uniq -c | sort -rn
     34 YouTube gives no reason
      7 This video is no longer available because the YouTube account associated with this video has been terminated.
      1 This video is no longer available due to a privacy claim by a third party
      1 It was removed following a copyright removal request by Warner Music Group
      1 It was removed following a copyright removal request by Lakeshore Records
      1 It was removed following a copyright removal request by Bensound
```

That crawl took about a minute.

**Dislikes are estimates.** YouTube stopped publishing them in 2021. `--dislikes` asks
[Return YouTube Dislike](https://returnyoutubedislike.com), which extrapolates from the users of its extension. It is off
by default because it sends the video IDs to that service, and it is limited to 100 videos a minute.

## Limits

- It reads the endpoints that youtube.com itself uses. They are undocumented and change without notice. When the crawl
  finds fewer videos than YouTube counts it says so, and when it cannot read the page it stops with an error instead of
  writing an empty file. A [weekly test](.github/workflows/live.yml) against the real site watches for changes.
- YouTube's terms restrict automated access. If you need a supported interface, use the official
  [YouTube Data API](https://developers.google.com/youtube/v3), which needs a key and has a daily quota.
- Only public and unlisted playlists. Mixes, Watch later and Liked videos exist only for the signed-in user.
- Titles arrive in English when the owner has added an English translation.
- If YouTube answers "too many requests", the crawl stops and saves what it has. Wait, then use `--resume`.

## Coming from the 2019 script

`crawler.py` signed in to Google through Selenium and printed the title of one video. It is gone, together with the
`YOUTUBE_USERNAME` and `YOUTUBE_PASSWORD` variables; remove them from your environment.

## Development

```sh
uv sync
uv run pytest           # offline, against recorded pages
uv run pytest -m live   # against YouTube
uv run ruff check .
```

`parse.py` holds everything that knows YouTube's page format and is the place to look when a field goes missing.

## License

[MIT](LICENSE)
