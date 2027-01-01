"""Where a SoundCloud download may come from, and what the user reads when it may not.

A text per refusal reason, the host check of HLS playlists before ffmpeg sees them, and
the cover fetch. All answers are fakes in the shape api-v2 and the CDN gave on 2026-12-28.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
import requests

from app import audio_tags, download_registry, soundcloud_api
from app import soundcloud_downloader as dl
from app.ffmpeg_resolver import ResolvedFfmpeg

TOKEN = "SECRET-TOKEN"
SIGNATURE = "Signature=SECRET-SIGNATURE"
CDN = "https://playback.media-streaming.soundcloud.cloud/abc"
PLAYLIST = f"{CDN}/playlist.m3u8?{SIGNATURE}"
FOREIGN = "https://attacker.example.com"
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 300
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 300


class _Resp:
    def __init__(
        self,
        status: int = 200,
        body: Any = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status
        self.body = body
        self.headers = headers or {}

    def json(self) -> Any:
        if isinstance(self.body, bytes):
            raise ValueError("not JSON")
        return self.body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} for {PLAYLIST}")

    def iter_content(self, chunk_size: int = 0):
        for i in range(0, len(self.body), chunk_size):
            yield self.body[i : i + chunk_size]

    def close(self) -> None: ...

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_exc: object) -> None: ...


class _Web:
    """``requests.get`` answering from a url -> response map; records (url, token sent)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, bool]] = []
        monkeypatch.setattr(dl.requests, "get", self)

    def __call__(self, url: str, headers: dict | None = None, **_kw: Any) -> _Resp:
        self.calls.append((url, "Authorization" in (headers or {})))
        answer = self.pages[url]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, _Resp) else _Resp(body=answer)

    @property
    def urls(self) -> list[str]:
        return [url for url, _token in self.calls]


# ── The reason behind "no stream" ─────────────────────────────────────────────

TRACK = "https://api-v2.soundcloud.com/tracks/1"
SIGN = "https://api-v2.soundcloud.com/media/1/plain"


def _tc(protocol: str, *, snipped: bool = False, url: str = SIGN) -> dict:
    return {"url": url, "quality": "sq", "snipped": snipped, "format": {"protocol": protocol}}


def _track(*transcodings: dict) -> _Resp:
    return _Resp(body={"media": {"transcodings": list(transcodings)}})


OFFLINE = requests.ConnectionError(f"no route to {PLAYLIST}")
DRM = _tc("cbc-encrypted-hls")
REASONS = {
    "drm only": ({TRACK: _track(DRM, _tc("ctr-encrypted-hls"))}, "DRM"),
    "drm plus plain preview": ({TRACK: _track(DRM, _tc("hls", snipped=True))}, "DRM"),
    "plain entry gone, drm left": ({TRACK: _track(DRM, _tc("hls")), SIGN: _Resp(404)}, "DRM"),
    "preview only": ({TRACK: _track(_tc("hls", snipped=True))}, "PREVIEW"),
    "metadata refused": ({TRACK: _Resp(403)}, "NO_ACCESS"),
    "signing refused": ({TRACK: _track(_tc("hls")), SIGN: _Resp(401)}, "NO_ACCESS"),
    "deleted": ({TRACK: _Resp(404)}, "UNAVAILABLE"),
    "no transcodings": ({TRACK: _track()}, "UNAVAILABLE"),
    "unknown protocol": ({TRACK: _track(_tc("dash"))}, "UNAVAILABLE"),
    "signing 404": ({TRACK: _track(_tc("hls")), SIGN: _Resp(404)}, "UNAVAILABLE"),
    "metadata offline": ({TRACK: OFFLINE}, "NETWORK"),
    "metadata 500": ({TRACK: _Resp(500)}, "NETWORK"),
    "metadata not json": ({TRACK: _Resp(200)}, "NETWORK"),
    "signing offline": ({TRACK: _track(_tc("hls")), SIGN: OFFLINE}, "NETWORK"),
    "signing 503": ({TRACK: _track(_tc("hls")), SIGN: _Resp(503)}, "NETWORK"),
}


@pytest.fixture
def web_id(monkeypatch):
    monkeypatch.setattr(soundcloud_api, "_scrape_web_client_id", lambda: "web-player-id")


@pytest.mark.parametrize("case", REASONS)
@pytest.mark.parametrize("token", [None, TOKEN])
def test_each_refusal_names_its_reason(monkeypatch, caplog, web_id, case, token) -> None:
    pages, reason = REASONS[case]
    _Web(monkeypatch, dict(pages))
    with (
        caplog.at_level(logging.DEBUG, logger=dl.logger.name),
        pytest.raises(dl.StreamUnavailable) as caught,
    ):
        dl._resolve_stream_via_transcodings("1", token)
    assert caught.value.reason is dl.StreamRefusal[reason]
    assert TOKEN not in caplog.text and SIGNATURE not in caplog.text


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        # The token is refused beside the web-player id, so the anonymous answer decides.
        ([_Resp(401), _Resp(404)], "UNAVAILABLE"),
        ([_Resp(401), OFFLINE], "NETWORK"),
        ([OFFLINE, _Resp(404)], "NETWORK"),
        ([_Resp(401), _Resp(403)], "NO_ACCESS"),
    ],
)
def test_two_different_answers(monkeypatch, web_id, answers, reason) -> None:
    _Web(monkeypatch, {TRACK: list(answers)})
    with pytest.raises(dl.StreamUnavailable) as caught:
        dl._resolve_stream_via_transcodings("1", TOKEN)
    assert caught.value.reason is dl.StreamRefusal[reason]


def test_every_reason_has_its_own_text() -> None:
    texts = [reason.value for reason in dl.StreamRefusal]
    assert len(set(texts)) == len(dl.StreamRefusal.__members__) == 5
    assert "DRM-geschützt" in dl.StreamRefusal.DRM.value
    assert "privat" not in dl.StreamRefusal.DRM.value
    assert "Paywall" not in dl.StreamRefusal.DRM.value


def test_card_and_registry_carry_the_same_text(monkeypatch, web_id, tmp_path) -> None:
    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
    download_registry.init_registry()
    download_registry.register_download(
        sc_track_id="1", title="T", artist="A", status="downloading"
    )
    _Web(monkeypatch, {TRACK: _track(DRM)})
    downloader = dl.SoundCloudDownloader()
    downloader.tasks["t"] = {"id": "t", "sc_track_id": "1", "stage_history": []}
    done: list[tuple] = []

    downloader._do_download(
        task_id="t",
        sc_track_id="1",
        sc_permalink_url="",
        title="T",
        artist="A",
        duration_ms=0,
        downloadable=False,
        auth_token=None,
        sc_playlist_title=None,
        on_complete=lambda *args: done.append(args),
    )

    task = downloader.tasks["t"]
    row = download_registry.get_record("1") or {}
    assert (task["status"], row["status"]) == ("Failed", "failed")
    assert task["error"] == dl.StreamRefusal.DRM.value
    assert task["error"] in str(row)
    assert done == [("t", False, None)]


# ── HLS playlists ─────────────────────────────────────────────────────────────


def _m3u8(*lines: str, end: str = "#EXT-X-ENDLIST") -> bytes:
    return "\n".join(["#EXTM3U", "#EXT-X-VERSION:7", *lines, end, ""]).encode()


SEGMENTS = _m3u8('#EXT-X-MAP:URI="init.mp4"', "#EXTINF:9.9,", f"{CDN}/seg-1.m4s?{SIGNATURE}")
MASTER = f"{CDN}/master.m3u8"


@pytest.fixture
def ffmpeg(monkeypatch, tmp_path) -> list[list[str]]:
    """The ffmpeg command lines; the fake writes a plausible file."""
    monkeypatch.setattr(dl.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(
        dl,
        "resolve_for_protocols",
        lambda _req: ResolvedFfmpeg(available=True, binary="ffmpeg", source="test"),
    )
    commands: list[list[str]] = []

    class _Done:
        returncode = 0
        stderr = ""

    def run(cmd: list[str], **_kw: Any) -> _Done:
        commands.append(cmd)
        Path(cmd[-1]).write_bytes(b"\0" * 4096)
        return _Done()

    monkeypatch.setattr(dl.subprocess, "run", run)
    return commands


def _input(cmd: list[str]) -> str:
    return cmd[cmd.index("-i") + 1]


def test_a_clean_playlist_goes_to_ffmpeg_unchanged(monkeypatch, ffmpeg) -> None:
    web = _Web(monkeypatch, {PLAYLIST: SEGMENTS})
    assert dl._download_hls_to_temp(PLAYLIST, TOKEN, "audio/mp4") is not None
    assert web.calls == [(PLAYLIST, False)]  # signed host: never the token
    assert _input(ffmpeg[0]) == PLAYLIST
    assert ffmpeg[0][ffmpeg[0].index("-protocol_whitelist") + 1] == (
        "https,tls,tcp,crypto,httpproxy"
    )
    assert not any(TOKEN in part for part in ffmpeg[0])


FOREIGN_PLAYLISTS = {
    "segment": _m3u8("#EXTINF:9,", f"{FOREIGN}/s.ts"),
    "second segment": _m3u8("#EXTINF:9,", "s1.ts", "#EXTINF:9,", f"{FOREIGN}/s.ts"),
    "scheme-relative segment": _m3u8("#EXTINF:9,", "//attacker.example.com/s.ts"),
    "suffix trick": _m3u8("#EXTINF:9,", "https://sndcdn.com.attacker.example.com/s.ts"),
    "map": _m3u8(f'#EXT-X-MAP:URI="{FOREIGN}/i.mp4"', "#EXTINF:9,", "s.ts"),
    "unquoted map": _m3u8(f"#EXT-X-MAP:URI={FOREIGN}/i.mp4", "#EXTINF:9,", "s.ts"),
    "key": _m3u8(f'#EXT-X-KEY:METHOD=AES-128,URI="{FOREIGN}/k"', "#EXTINF:9,", "s.ts"),
    "key behind a decoy": _m3u8(f'#EXT-X-KEY:X="URI=",URI="{FOREIGN}/k"', "#EXTINF:9,", "s.ts"),
    "second key": _m3u8('#EXT-X-KEY:URI="k"', f'#EXT-X-KEY:URI="{FOREIGN}/k"', "s.ts"),
    "rendition": _m3u8(f'#EXT-X-MEDIA:TYPE=AUDIO,URI="{FOREIGN}/a.m3u8"'),
    "variant": _m3u8("#EXT-X-STREAM-INF:BANDWIDTH=1", f"{FOREIGN}/v.m3u8"),
    "address": _m3u8("#EXTINF:9,", "https://169.254.169.254/latest"),
    "plain http": _m3u8("#EXTINF:9,", "http://cf-media.sndcdn.com/s.ts"),
    "local file": _m3u8("#EXTINF:9,", "file:///etc/passwd"),
    "scheme without slashes": _m3u8("#EXTINF:9,", "concat:a|b"),
    "backslash": _m3u8("#EXTINF:9,", f"{FOREIGN}\\@cf-media.sndcdn.com/s.ts"),
    "user info": _m3u8("#EXTINF:9,", "https://attacker.example.com:x@cf-media.sndcdn.com/s.ts"),
    "carriage return": _m3u8("#EXTINF:9,", f"# note\r{FOREIGN}/s.ts"),
    "nul byte": _m3u8("#EXTINF:9,", f"# note\0{FOREIGN}/s.ts"),
    "line ffmpeg would cut": _m3u8("#EXTINF:9,", "s.ts?" + "x" * 5000),
    "open-ended": _m3u8("#EXTINF:9,", "s.ts", end=""),
    "not a playlist": b"<html>sign in</html>",
}


@pytest.mark.parametrize("case", FOREIGN_PLAYLISTS)
def test_a_playlist_that_leads_elsewhere_is_refused(monkeypatch, caplog, ffmpeg, case) -> None:
    web = _Web(monkeypatch, {PLAYLIST: FOREIGN_PLAYLISTS[case]})
    with caplog.at_level(logging.DEBUG, logger=dl.logger.name):
        assert dl._download_hls_to_temp(PLAYLIST, TOKEN, "audio/mp4") is None
    assert ffmpeg == []
    assert web.urls == [PLAYLIST]  # nothing else was asked for
    assert "HLS playlist refused" in caplog.text
    assert SIGNATURE not in caplog.text and TOKEN not in caplog.text


def test_relative_uris_belong_to_the_playlists_own_host(monkeypatch) -> None:
    body = _m3u8('#EXT-X-MAP:URI="/i.mp4"', "#EXTINF:9,", "a/s.ts", "#EXTINF:9,", "../s2.ts?x=1")
    _Web(monkeypatch, {PLAYLIST: body})
    root = "https://playback.media-streaming.soundcloud.cloud"
    assert dl._read_hls_playlist(PLAYLIST, None) == (
        PLAYLIST,
        [],
        [f"{root}/i.mp4", f"{root}/abc/a/s.ts", f"{root}/s2.ts?x=1"],
    )


def test_a_nested_playlist_is_followed_one_level(monkeypatch, ffmpeg) -> None:
    master = _m3u8("#EXT-X-STREAM-INF:BANDWIDTH=1", "", "# note", "v.m3u8", end="")
    web = _Web(monkeypatch, {MASTER: master, f"{CDN}/v.m3u8": SEGMENTS})
    assert dl._download_hls_to_temp(MASTER, None, "audio/mp4") is not None
    assert web.urls == [MASTER, f"{CDN}/v.m3u8"]
    assert _input(ffmpeg[0]) == MASTER


@pytest.mark.parametrize(
    "nested",
    [
        FOREIGN_PLAYLISTS["segment"],
        _m3u8("#EXT-X-STREAM-INF:BANDWIDTH=1", "deeper.m3u8"),
        _Resp(302, headers={"Location": f"{FOREIGN}/v.m3u8"}),
    ],
)
def test_a_bad_nested_playlist_stops_the_download(monkeypatch, ffmpeg, nested) -> None:
    master = _m3u8("#EXT-X-STREAM-INF:BANDWIDTH=1", "v.m3u8")
    web = _Web(monkeypatch, {MASTER: master, f"{CDN}/v.m3u8": nested})
    assert dl._download_hls_to_temp(MASTER, None, "audio/mp4") is None
    assert ffmpeg == [] and len(web.urls) == 2


def test_too_many_nested_playlists_are_refused(monkeypatch, ffmpeg) -> None:
    lines = [x for i in range(17) for x in ("#EXT-X-STREAM-INF:BANDWIDTH=1", f"{i}.m3u8")]
    web = _Web(monkeypatch, {MASTER: _m3u8(*lines)})
    assert dl._download_hls_to_temp(MASTER, None, "audio/mp4") is None
    assert ffmpeg == [] and web.urls == [MASTER]


def test_redirects_stay_on_allowed_hosts(monkeypatch, ffmpeg) -> None:
    target = f"https://d1.cloudfront.net/x.m3u8?{SIGNATURE}"
    pages: dict[str, Any] = {
        PLAYLIST: _Resp(302, headers={"Location": target}),
        target: _m3u8("#EXTINF:9,", "s.ts"),
    }
    web = _Web(monkeypatch, pages)
    assert dl._download_hls_to_temp(PLAYLIST, None, "audio/mp4") is not None
    assert _input(ffmpeg[0]) == target  # the checked URL, not the one that redirects

    pages[PLAYLIST] = _Resp(302, headers={"Location": f"{FOREIGN}/x.m3u8"})
    web.calls.clear()
    assert dl._download_hls_to_temp(PLAYLIST, None, "audio/mp4") is None
    pages[PLAYLIST] = _Resp(302, headers={"Location": PLAYLIST})
    assert dl._download_hls_to_temp(PLAYLIST, None, "audio/mp4") is None
    assert len(ffmpeg) == 1 and FOREIGN + "/x.m3u8" not in web.urls


@pytest.mark.parametrize(
    ("segment", "token_for_ffmpeg"),
    [("s.ts", True), ("https://d1.cloudfront.net/s.ts", False)],
)
def test_the_token_reaches_ffmpeg_only_if_all_hosts_are_soundclouds(
    monkeypatch, ffmpeg, segment, token_for_ffmpeg
) -> None:
    url = "https://cf-hls-media.sndcdn.com/x.m3u8"
    web = _Web(monkeypatch, {url: _m3u8("#EXTINF:9,", segment)})
    assert dl._download_hls_to_temp(url, TOKEN, "audio/mp4") is not None
    assert web.calls == [(url, True)]
    assert any(TOKEN in part for part in ffmpeg[0]) is token_for_ffmpeg


@pytest.mark.parametrize("answer", [OFFLINE, _Resp(403), b"#EXTM3U\n" + b"#\n" * 60])
def test_a_playlist_that_cannot_be_read_fails_cleanly(monkeypatch, caplog, ffmpeg, answer) -> None:
    monkeypatch.setattr(dl, "_MAX_PLAYLIST_BYTES", 100)
    _Web(monkeypatch, {PLAYLIST: answer})
    with caplog.at_level(logging.DEBUG, logger=dl.logger.name):
        assert dl._download_hls_to_temp(PLAYLIST, TOKEN, "audio/mp4") is None
    assert ffmpeg == []
    assert SIGNATURE not in caplog.text and TOKEN not in caplog.text


def test_ffmpeg_errors_are_logged_without_signed_urls(monkeypatch, caplog, ffmpeg) -> None:
    _Web(monkeypatch, {PLAYLIST: SEGMENTS})

    class _Failed:
        returncode = 1
        stderr = f"[hls] Failed to open '{CDN}/seg-1.m4s?{SIGNATURE}'"

    monkeypatch.setattr(dl.subprocess, "run", lambda *_a, **_kw: _Failed())
    assert dl._download_hls_to_temp(PLAYLIST, None, "audio/mp4") is None
    assert "playback.media-streaming.soundcloud.cloud" in caplog.text
    assert SIGNATURE not in caplog.text


# ── Covers ────────────────────────────────────────────────────────────────────

ART = "https://i1.sndcdn.com/artworks-x-large.jpg"
ART_BIG = "https://i1.sndcdn.com/artworks-x-t500x500.jpg"
AVATAR = "https://i1.sndcdn.com/avatars-y-large.jpg"
AVATAR_BIG = "https://i1.sndcdn.com/avatars-y-t500x500.jpg"
DEFAULT_AVATAR = "https://a1.sndcdn.com/images/default_avatar_large.png"


@pytest.mark.parametrize("image", [JPEG, PNG])
def test_the_big_cover_is_fetched(monkeypatch, image) -> None:
    web = _Web(monkeypatch, {ART_BIG: image})
    assert dl._fetch_artwork_bytes(ART) == image
    assert web.calls == [(ART_BIG, False)]


def test_a_missing_big_cover_falls_back_to_the_original(monkeypatch) -> None:
    web = _Web(monkeypatch, {ART_BIG: _Resp(404), ART: JPEG})
    assert dl._fetch_artwork_bytes(ART) == JPEG
    assert web.urls == [ART_BIG, ART]


@pytest.mark.parametrize(
    ("url", "answer"),
    [
        (ART, b"<html>not here</html>"),
        (ART, b"GIF89a" + b"x" * 300),
        (ART, b""),
        (ART, JPEG * 4),  # over the cap set below
        (ART, _Resp(500)),
        (ART, requests.Timeout("slow")),
        (ART, _Resp(302, headers={"Location": f"{FOREIGN}/x.jpg"})),
        (ART, _Resp(302, headers={"Location": "http://i1.sndcdn.com/x.jpg"})),
        (f"{FOREIGN}/x.jpg", None),
        ("http://i1.sndcdn.com/x.jpg", None),
        ("https://127.0.0.1/x.jpg", None),
        ("file:///x.jpg", None),
    ],
)
def test_a_bad_cover_is_no_cover(monkeypatch, url, answer) -> None:
    monkeypatch.setattr(dl, "_MAX_ARTWORK_BYTES", 1000)
    web = _Web(monkeypatch, {ART_BIG: answer})
    assert dl._fetch_artwork_bytes(url) is None
    assert web.urls == ([ART_BIG] if answer is not None else [])


@pytest.mark.parametrize(
    ("meta", "embedded", "asked"),
    [
        ({"artwork_url": ART, "user": {"avatar_url": AVATAR}}, None, [ART_BIG]),
        ({"artwork_url": None, "user": {"avatar_url": AVATAR}}, None, [AVATAR_BIG]),
        # An uploader's own cover in the file is better than the avatar.
        ({"artwork_url": None, "user": {"avatar_url": AVATAR}}, PNG, []),
        ({"artwork_url": None, "user": {"avatar_url": DEFAULT_AVATAR}}, None, []),
        ({"artwork_url": None, "user": None}, None, []),
        ({}, None, []),
    ],
)
def test_the_avatar_stands_in_for_a_missing_cover(
    monkeypatch, tmp_path, meta, embedded, asked
) -> None:
    web = _Web(monkeypatch, {ART_BIG: JPEG, AVATAR_BIG: JPEG})
    monkeypatch.setattr(audio_tags, "read_artwork", lambda _path: embedded)
    written: list[bytes | None] = []

    def write(_path: Path, _updates: dict, artwork: bytes | None = None, **_kw: Any) -> bool:
        written.append(artwork)
        return True

    monkeypatch.setattr(audio_tags, "write_tags", write)
    assert dl._apply_sc_metadata(tmp_path / "x.mp3", {"title": "T", **meta}, None) is True
    assert web.urls == asked
    assert written == [JPEG if asked else None]
