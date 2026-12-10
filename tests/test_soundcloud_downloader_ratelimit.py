"""HTTP 429 on the downloader's own SoundCloud API calls: wait, retry, then say so.

Before, a 429 from api-v2 failed the track as "no stream available (private or
paywall)" on the first answer. ``requests.get`` and ``time.sleep`` are faked.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import download_registry, soundcloud_api
from app import soundcloud_downloader as dl


class _Resp:
    def __init__(self, status: int = 200, body: Any = None, headers: dict | None = None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.url = ""
        self.closed = False

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise dl.requests.HTTPError(f"HTTP {self.status_code}")

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(dl.time, "sleep", waited.append)
    monkeypatch.setattr(soundcloud_api, "_scrape_web_client_id", lambda: "web-id")
    return waited


def _replay(monkeypatch, responses: list[_Resp]) -> list[str]:
    urls: list[str] = []

    def get(url, **_kw):
        urls.append(url)
        return responses.pop(0)

    monkeypatch.setattr(dl.requests, "get", get)
    return urls


def test_a_429_waits_as_told_and_retries(monkeypatch, sleeps) -> None:
    limited = [
        _Resp(429, headers={"Retry-After": "5"}),
        _Resp(429, body={"errors": [{"meta": {"reset_time": 7}}]}),
        _Resp(200, body={"ok": True}),
    ]
    urls = _replay(monkeypatch, limited)

    resp = dl._api_get("https://api-v2.soundcloud.com/tracks/1", timeout=1)

    assert resp.status_code == 200 and len(urls) == 3
    assert sleeps == [5.0, 7.0]


def test_a_limit_that_outlasts_the_retries_raises(monkeypatch, sleeps) -> None:
    answers = [_Resp(429, headers={"Retry-After": "900"}) for _ in range(4)]
    urls = _replay(monkeypatch, list(answers))

    with pytest.raises(dl.SoundCloudRateLimited):
        dl._api_get("https://api-v2.soundcloud.com/tracks/1", timeout=1)

    assert len(urls) == 1 + dl._MAX_429_RETRIES
    assert sleeps == [dl._MAX_429_WAIT_S] * dl._MAX_429_RETRIES  # capped, not 900 s
    assert all(r.closed for r in answers)


def test_other_statuses_pass_straight_through(monkeypatch, sleeps) -> None:
    _replay(monkeypatch, [_Resp(403)])
    assert dl._api_get("https://api-v2.soundcloud.com/tracks/1").status_code == 403
    assert sleeps == []


def test_the_stream_resolve_survives_a_short_limit(monkeypatch, sleeps) -> None:
    track = {
        "media": {
            "transcodings": [
                {
                    "url": "https://api-v2.soundcloud.com/media/x/stream/progressive",
                    "quality": "sq",
                    "snipped": False,
                    "format": {"protocol": "progressive", "mime_type": "audio/mpeg"},
                }
            ]
        }
    }
    _replay(
        monkeypatch,
        [
            _Resp(429, headers={"Retry-After": "1"}),
            _Resp(200, body=track),
            _Resp(429, headers={"Retry-After": "1"}),
            _Resp(200, body={"url": "https://cf-media.sndcdn.com/x.mp3"}),
        ],
    )

    out = dl._resolve_stream_via_transcodings("1", None, allow_aggressive=False)

    assert out is not None and out["url"] == "https://cf-media.sndcdn.com/x.mp3"
    assert sleeps == [1.0, 1.0]


def test_tag_metadata_gives_up_quietly(monkeypatch, sleeps) -> None:
    _replay(monkeypatch, [_Resp(429) for _ in range(4)])
    assert dl._fetch_sc_metadata("1", None) is None


def test_a_rate_limited_download_fails_with_the_reason(monkeypatch, sleeps, tmp_path) -> None:
    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
    download_registry.init_registry()
    download_registry.register_download(
        sc_track_id="9", title="T", artist="A", status="downloading"
    )
    _replay(monkeypatch, [_Resp(429, headers={"Retry-After": "1"}) for _ in range(4)])
    downloader = dl.SoundCloudDownloader()
    downloader.tasks["t"] = {"id": "t", "sc_track_id": "9", "stage_history": []}

    downloader._do_download(
        task_id="t",
        sc_track_id="9",
        sc_permalink_url="",
        title="T",
        artist="A",
        duration_ms=0,
        downloadable=False,
        auth_token=None,
        sc_playlist_title=None,
        on_complete=None,
    )

    task = downloader.tasks["t"]
    assert task["status"] == "Error" and "429" in task["error"]
    assert "Paywall" not in task["error"]
    row = download_registry.get_record("9")
    assert row["status"] == "failed"  # a later request downloads it again
