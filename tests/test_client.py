import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from youtube_crawler import Blocked, NetworkError, client


@pytest.fixture
def server(monkeypatch):
    """A local server that answers with the queued (status, body) pairs, repeating the last."""

    class Handler(BaseHTTPRequestHandler):
        answers, hits = [], 0

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            status, body = Handler.answers[min(Handler.hits, len(Handler.answers) - 1)]
            Handler.hits += 1
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(client, "BASE", f"http://127.0.0.1:{httpd.server_port}/")
    yield Handler
    httpd.shutdown()
    httpd.server_close()


def test_retries_until_it_works(server):
    server.answers = [(503, b""), (200, b"<html>not json"), (200, b'{"ok": 1}')]
    assert client.Client(backoff=0).youtube("next") == {"ok": 1}


@pytest.mark.parametrize(
    ("status", "error", "hits"), [(429, Blocked, 4), (500, NetworkError, 4), (404, client.NotFound, 1)]
)
def test_gives_up(server, status, error, hits):
    server.answers = [(status, b"")]
    with pytest.raises(error):
        client.Client(backoff=0).youtube("next")
    assert server.hits == hits


def test_dislikes_are_spaced_out(monkeypatch):
    waits = []
    monkeypatch.setattr(client.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(client.time, "sleep", waits.append)
    monkeypatch.setattr(client.Client, "_json", lambda self, request: {"dislikes": 5})
    c = client.Client()
    assert [c.dislikes("a"), c.dislikes("b"), c.dislikes("c")] == [5, 5, 5]
    assert waits == pytest.approx([0, client.DISLIKES_INTERVAL, 2 * client.DISLIKES_INTERVAL])
