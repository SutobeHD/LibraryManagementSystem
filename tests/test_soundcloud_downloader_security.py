"""Security regression tests for app/soundcloud_downloader.

Pins the URL allowlists used by the downloader's SSRF + token-leak guards.
Future changes to `_ALLOWED_CDN_HOST_SUFFIXES` / `_SC_FIRST_PARTY_HOST_SUFFIXES`
must keep these assertions green — they encode the security model.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import soundcloud_api
from app import soundcloud_downloader as dl
from app.ffmpeg_resolver import ResolvedFfmpeg
from app.soundcloud_downloader import (
    _MAX_DOWNLOAD_BYTES,
    _is_allowed_cdn_url,
    _is_sc_first_party_url,
    _normalize_track_id,
)


class TestCdnAllowlist:
    """`_is_allowed_cdn_url` blocks the full SSRF surface."""

    @pytest.mark.parametrize(
        "url",
        [
            "https://cf-media.sndcdn.com/foo.mp3",
            "https://cf-hls-media.sndcdn.com/playlist.m3u8",
            "https://sndcdn.com/asset",
            "https://api.soundcloud.com/tracks/1/download",
            "https://api-v2.soundcloud.com/tracks/1",
            "https://secure.soundcloud.com/oauth/token",
            "https://s3-fra.amazonaws.com/sc-stream/x.mp3",
            "https://d1234.cloudfront.net/x.mp3",
            "https://sc-akamai.akamaihd.net/x.mp3",
            "https://x.akamaized.net/x.mp3",
            # Where api-v2 puts signed HLS playlists today (PC test 2026-11-28).
            "https://playback.media-streaming.soundcloud.cloud/abc/aac_160k/x/playlist.m3u8",
        ],
    )
    def test_known_sc_hosts_allowed(self, url: str) -> None:
        assert _is_allowed_cdn_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            # Confused-deputy suffix attack — `.com.attacker.com` ends in
            # `.attacker.com`, not `.sndcdn.com`.
            "https://evil.sndcdn.com.attacker.com/x",
            "https://attacker.example.com/x",
            # Plain non-SC host
            "https://example.com/foo.mp3",
            # IP literals (no DNS name → can't be a known CDN)
            "http://169.254.169.254/latest/meta-data/iam/info",  # AWS metadata
            "https://127.0.0.1/x",
            "https://10.0.0.5/x",
            "https://[::1]/x",
            # Non-http(s) schemes
            "file:///etc/passwd",
            "ftp://files.example.com/x",
            "gopher://x/",
            "javascript:alert(1)",
            # Only the media-streaming subtree of soundcloud.cloud is a known CDN.
            "https://soundcloud.cloud/x",
            "https://evil.soundcloud.cloud/x",
            "https://media-streaming.soundcloud.cloud.attacker.com/x",
            # Garbage
            "",
            "not-a-url",
            "http://",
        ],
    )
    def test_hostile_urls_rejected(self, url: str) -> None:
        assert _is_allowed_cdn_url(url) is False


class TestFirstPartyDetection:
    """`_is_sc_first_party_url` decides where the OAuth token may be sent."""

    @pytest.mark.parametrize(
        "url",
        [
            "https://api.soundcloud.com/me",
            "https://api-v2.soundcloud.com/tracks/1",
            "https://secure.soundcloud.com/oauth/token",
            "https://cf-hls-media.sndcdn.com/playlist.m3u8",
            "https://soundcloud.com/resolve",
            "https://sndcdn.com/anything",
        ],
    )
    def test_first_party_hosts_accepted(self, url: str) -> None:
        assert _is_sc_first_party_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            # Signed CDN URLs must NOT receive the OAuth token.
            "https://s3-fra.amazonaws.com/sc-stream/x.mp3?signature=…",
            "https://d1234.cloudfront.net/x.mp3",
            "https://x.akamaihd.net/x.mp3",
            # Signed HLS playlist host: allowlisted for the GET, never for the token.
            "https://playback.media-streaming.soundcloud.cloud/abc/playlist.m3u8",
            # Suffix-attack
            "https://sndcdn.com.attacker.com/x",
            # Plain non-SC
            "https://example.com/x",
            # http (must be https for credential transport)
            "http://api.soundcloud.com/me",
        ],
    )
    def test_third_party_hosts_blocked(self, url: str) -> None:
        assert _is_sc_first_party_url(url) is False


class TestNormalizeTrackIdHardening:
    """Length-cap on `_normalize_track_id` blocks CPU-DoS via `ast.literal_eval`."""

    def test_oversized_input_rejected(self) -> None:
        # 3000 chars of plausibly-tuple-ish nonsense — would otherwise hit
        # ast.literal_eval with a pathological literal.
        evil = "(" + "1" * 3000 + ",)"
        assert _normalize_track_id(evil) is None

    def test_normal_id_passes(self) -> None:
        assert _normalize_track_id("1778088975330") == "1778088975330"

    def test_int_passes(self) -> None:
        assert _normalize_track_id(1778088975330) == "1778088975330"

    def test_legacy_tuple_blob_still_recoverable(self) -> None:
        # The historical bug we wrote this function to clean up.
        legacy = "('1778088975330', {'bpm': 154.0})"
        assert _normalize_track_id(legacy) == "1778088975330"

    def test_none_passes_through(self) -> None:
        assert _normalize_track_id(None) is None


class TestSizeLimits:
    """The byte-budget constant must stay sane — too small breaks WAV/FLAC,
    too large defeats the disk-exhaustion guard."""

    def test_budget_is_at_least_500_mib(self) -> None:
        # Real SC originals can be 300-400 MB (long DJ sets uploaded as WAV).
        assert _MAX_DOWNLOAD_BYTES >= 500 * 1024 * 1024

    def test_budget_is_at_most_4_gib(self) -> None:
        # Above 4 GiB we'd risk filling small SSDs with a single bad download.
        assert _MAX_DOWNLOAD_BYTES <= 4 * 1024 * 1024 * 1024


# ---------------------------------------------------------------------------
# Network paths with fakes: the guards hold where the bytes actually move.
# ---------------------------------------------------------------------------

_TOKEN = "tok-secret-123"


class _Resp:
    def __init__(
        self,
        status: int = 200,
        body: Any = None,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
        url: str = "",
    ) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self._chunks = chunks or []
        self.url = url
        self.closed = False

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise dl.requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size: int = 0):
        yield from self._chunks

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class _Recorder:
    """Stands in for `requests.get`; records (url, token sent?) and replays responses."""

    def __init__(self, responses: list[_Resp]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, bool]] = []

    def __call__(self, url: str, headers: dict | None = None, **kw: Any) -> _Resp:
        auth = (headers or {}).get("Authorization", "")
        self.calls.append((url, _TOKEN in auth))
        return self.responses.pop(0)


@pytest.fixture
def tmp_tempdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(dl.tempfile, "tempdir", str(tmp_path))
    return tmp_path


class TestStreamToTemp:
    def test_non_allowlisted_host_makes_no_request(self, monkeypatch, tmp_tempdir) -> None:
        rec = _Recorder([])
        monkeypatch.setattr(dl.requests, "get", rec)
        assert dl._stream_file_to_temp("https://attacker.example.com/x.mp3", _TOKEN) is None
        assert rec.calls == []

    def test_advertised_oversize_aborts_before_body(self, monkeypatch, tmp_tempdir) -> None:
        big = str(_MAX_DOWNLOAD_BYTES + 1)
        resp = _Resp(headers={"Content-Length": big, "Content-Type": "audio/mpeg"}, chunks=[b"x"])
        monkeypatch.setattr(dl.requests, "get", _Recorder([resp]))
        assert dl._stream_file_to_temp("https://cf-media.sndcdn.com/x.mp3", _TOKEN) is None
        assert resp.closed
        assert list(tmp_tempdir.iterdir()) == []

    def test_body_over_cap_without_content_length_is_dropped(
        self, monkeypatch, tmp_tempdir
    ) -> None:
        monkeypatch.setattr(dl, "_MAX_DOWNLOAD_BYTES", 10)
        resp = _Resp(headers={"Content-Type": "audio/mpeg"}, chunks=[b"123456", b"789012"])
        monkeypatch.setattr(dl.requests, "get", _Recorder([resp]))
        assert dl._stream_file_to_temp("https://cf-media.sndcdn.com/x.mp3", _TOKEN) is None
        assert list(tmp_tempdir.iterdir()) == []  # partial temp file removed

    @pytest.mark.parametrize(
        ("url", "token_sent"),
        [
            ("https://cf-media.sndcdn.com/x.mp3", True),
            ("https://s3-fra.amazonaws.com/sc/x.mp3?Signature=abc", False),
            ("https://playback.media-streaming.soundcloud.cloud/x/file.mp3", False),
        ],
    )
    def test_token_only_on_first_party(self, monkeypatch, tmp_tempdir, url, token_sent) -> None:
        rec = _Recorder([_Resp(headers={"Content-Type": "audio/mpeg"}, chunks=[b"a" * 2048])])
        monkeypatch.setattr(dl.requests, "get", rec)
        out = dl._stream_file_to_temp(url, _TOKEN)
        assert out is not None and out.stat().st_size == 2048
        assert rec.calls == [(url, token_sent)]


class TestOfficialDownloadRedirect:
    def test_redirect_off_allowlist_is_refused(self, monkeypatch) -> None:
        rec = _Recorder([_Resp(url="https://attacker.example.com/loot.mp3")])
        monkeypatch.setattr(dl.requests, "get", rec)
        assert dl._resolve_official_download_url("123", _TOKEN) is None


class TestHlsCommand:
    def _run(self, monkeypatch, m3u8: str) -> list[str]:
        monkeypatch.setattr(
            dl,
            "resolve_for_protocols",
            lambda _req: ResolvedFfmpeg(available=True, binary="ffmpeg", source="test"),
        )
        seen: list[list[str]] = []

        class _Done:
            returncode = 0
            stderr = ""

        def fake_run(cmd, **kw):
            seen.append(cmd)
            Path(cmd[-1]).write_bytes(b"\0" * 4096)
            return _Done()

        monkeypatch.setattr(dl.subprocess, "run", fake_run)
        playlist = b"#EXTM3U\n#EXTINF:9,\nseg-1.ts\n#EXT-X-ENDLIST\n"
        monkeypatch.setattr(dl.requests, "get", lambda *a, **kw: _Resp(chunks=[playlist]))
        assert dl._download_hls_to_temp(m3u8, _TOKEN, 'audio/mp4; codecs="mp4a.40.2"')
        return seen[0]

    def test_signed_playlist_gets_no_token_and_keeps_guards(self, monkeypatch, tmp_tempdir) -> None:
        cmd = self._run(monkeypatch, "https://playback.media-streaming.soundcloud.cloud/x.m3u8")
        assert not any(_TOKEN in part for part in cmd)
        assert cmd[cmd.index("-protocol_whitelist") + 1] == "https,tls,tcp,crypto,httpproxy"
        assert cmd[cmd.index("-fs") + 1] == str(_MAX_DOWNLOAD_BYTES)

    def test_first_party_playlist_gets_the_token(self, monkeypatch, tmp_tempdir) -> None:
        cmd = self._run(monkeypatch, "https://cf-hls-media.sndcdn.com/x.m3u8")
        assert cmd[cmd.index("-headers") + 1] == f"Authorization: OAuth {_TOKEN}\r\n"

    def test_hostile_playlist_never_reaches_ffmpeg(self, monkeypatch, tmp_tempdir) -> None:
        called: list[Any] = []
        monkeypatch.setattr(dl.subprocess, "run", lambda *a, **k: called.append(a))
        assert dl._download_hls_to_temp("https://attacker.example.com/x.m3u8", _TOKEN, "") is None
        assert called == []


class TestTranscodingResolve:
    """api-v2 path: web-player client_id; the token never goes to a URL off SoundCloud."""

    @staticmethod
    def _track(tc_url: str) -> dict:
        return {
            "track_authorization": "ta",
            "media": {
                "transcodings": [
                    {
                        "url": tc_url,
                        "quality": "sq",
                        "snipped": False,
                        "format": {"protocol": "hls", "mime_type": "audio/mpeg"},
                    }
                ]
            },
        }

    def test_v2_uses_web_player_client_id(self, monkeypatch) -> None:
        # api-v2 answers 403 to the OAuth app id from .env (PC test 2026-11-28).
        monkeypatch.setenv("SOUNDCLOUD_CLIENT_ID", "app-client-id")
        monkeypatch.setattr(soundcloud_api, "_scrape_web_client_id", lambda: "web-player-id")
        seen: list[dict] = []

        def get(url, headers=None, params=None, **kw):
            seen.append(dict(params or {}))
            if "/tracks/" in url:
                return _Resp(body=self._track("https://api-v2.soundcloud.com/media/x/stream/hls"))
            return _Resp(body={"url": "https://cf-hls-media.sndcdn.com/x.m3u8"})

        monkeypatch.setattr(dl.requests, "get", get)
        out = dl._resolve_stream_via_transcodings("1", None)
        assert isinstance(out, dict) and out["protocol"] == "hls"
        assert {p["client_id"] for p in seen} == {"web-player-id"}

        monkeypatch.setattr(
            dl.requests,
            "get",
            lambda url, **kw: (seen.append(kw["params"]), _Resp(body={"id": 1}))[1],
        )
        assert dl._fetch_sc_metadata("1", None) == {"id": 1}
        assert seen[-1]["client_id"] == "web-player-id"

    def test_web_client_id_falls_back_to_env_when_scrape_fails(self, monkeypatch) -> None:
        monkeypatch.setenv("SOUNDCLOUD_CLIENT_ID", "app-client-id")
        monkeypatch.setattr(soundcloud_api, "_scrape_web_client_id", lambda: None)
        assert soundcloud_api.get_sc_web_client_id() == "app-client-id"
        # The public-API getter is unchanged: env first, no scrape.
        monkeypatch.setattr(soundcloud_api, "_scrape_web_client_id", lambda: "web-player-id")
        assert soundcloud_api.get_sc_client_id() == "app-client-id"

    def test_token_not_sent_to_off_sc_transcoding_url(self, monkeypatch) -> None:
        monkeypatch.setattr(soundcloud_api, "_scrape_web_client_id", lambda: "web-player-id")
        rec = _Recorder(
            [
                _Resp(body=self._track("https://attacker.example.com/sign")),
                _Resp(body={"url": "https://cf-hls-media.sndcdn.com/x.m3u8"}),
            ]
        )
        monkeypatch.setattr(dl.requests, "get", rec)
        out = dl._resolve_stream_via_transcodings("1", _TOKEN)
        assert out is not None
        assert rec.calls[0] == ("https://api-v2.soundcloud.com/tracks/1", True)
        assert rec.calls[1] == ("https://attacker.example.com/sign", False)


def _tc(protocol: str, quality: str, preset: str) -> dict:
    return {
        "url": f"https://api-v2.soundcloud.com/media/x/{preset}/{protocol}",
        "quality": quality,
        "preset": preset,
        "snipped": False,
        "format": {"protocol": protocol, "mime_type": 'audio/mp4; codecs="mp4a.40.2"'},
    }


class TestTranscodingChoice:
    """Lists as api-v2 served them for liked tracks on 2026-11-28."""

    def _pick(
        self, monkeypatch, transcodings: list[dict], sign_status: dict[str, int] | None = None
    ) -> tuple[dict | dl.StreamRefusal, list[str]]:
        monkeypatch.setattr(soundcloud_api, "_scrape_web_client_id", lambda: "web-player-id")
        signed: list[str] = []

        def get(url, headers=None, params=None, **kw):
            if "/tracks/" in url:
                return _Resp(body={"media": {"transcodings": transcodings}})
            signed.append(url)
            preset = url.split("/")[-2]
            status = (sign_status or {}).get(preset, 200)
            return _Resp(
                status, body={"url": "https://playback.media-streaming.soundcloud.cloud/x.m3u8"}
            )

        monkeypatch.setattr(dl.requests, "get", get)
        try:
            return dl._resolve_stream_via_transcodings("1", None), signed
        except dl.StreamUnavailable as exc:
            return exc.reason, signed

    def test_snipped_only_track_is_refused_unsigned(self, monkeypatch) -> None:
        preview = {**_tc("progressive", "sq", "mp3_1_0"), "snipped": True}
        assert self._pick(monkeypatch, [preview]) == (dl.StreamRefusal.PREVIEW, [])

    def test_full_stream_beats_a_better_ranked_preview(self, monkeypatch) -> None:
        preview = {**_tc("progressive", "hq", "aac_256k"), "snipped": True}
        out, signed = self._pick(monkeypatch, [preview, _tc("hls", "lq", "aac_96k")])
        assert isinstance(out, dict) and out["quality"] == "lq"
        assert [url.split("/")[-2] for url in signed] == ["aac_96k"]

    def test_sq_beats_an_lq_entry_listed_first(self, monkeypatch) -> None:
        out, signed = self._pick(
            monkeypatch, [_tc("hls", "lq", "aac_96k"), _tc("hls", "sq", "abr_sq")]
        )
        assert isinstance(out, dict) and out["quality"] == "sq"
        assert signed == ["https://api-v2.soundcloud.com/media/x/abr_sq/hls"]

    def test_fixed_preset_beats_adaptive_at_equal_quality(self, monkeypatch) -> None:
        out, signed = self._pick(
            monkeypatch, [_tc("hls", "sq", "abr_sq"), _tc("hls", "sq", "aac_160k")]
        )
        assert isinstance(out, dict)
        assert signed == ["https://api-v2.soundcloud.com/media/x/aac_160k/hls"]

    def test_a_candidate_that_404s_on_signing_hands_over(self, monkeypatch) -> None:
        """Seen live: `abr_sq` 404s on signing, the fixed `lq` entry signs fine."""
        out, signed = self._pick(
            monkeypatch,
            [_tc("hls", "lq", "aac_96k"), _tc("hls", "sq", "abr_sq")],
            sign_status={"abr_sq": 404},
        )
        assert isinstance(out, dict) and out["quality"] == "lq"
        assert signed == [
            "https://api-v2.soundcloud.com/media/x/abr_sq/hls",
            "https://api-v2.soundcloud.com/media/x/aac_96k/hls",
        ]

    def test_a_403_on_signing_is_respected(self, monkeypatch) -> None:
        """SoundCloud refusing the account is final — no other candidate is tried."""
        out, signed = self._pick(
            monkeypatch,
            [_tc("hls", "lq", "aac_96k"), _tc("hls", "sq", "aac_160k")],
            sign_status={"aac_160k": 403},
        )
        assert out is dl.StreamRefusal.NO_ACCESS
        assert signed == ["https://api-v2.soundcloud.com/media/x/aac_160k/hls"]

    def test_plain_hls_is_found_behind_encrypted_entries(self, monkeypatch) -> None:
        out, signed = self._pick(
            monkeypatch,
            [_tc("cbc-encrypted-hls", "sq", "aac_160k"), _tc("hls", "sq", "aac_160k")],
        )
        assert isinstance(out, dict) and out["protocol"] == "hls"
        assert signed == ["https://api-v2.soundcloud.com/media/x/aac_160k/hls"]

    def test_drm_only_track_is_refused_without_signing(self, monkeypatch) -> None:
        out, signed = self._pick(
            monkeypatch,
            [
                _tc("cbc-encrypted-hls", "sq", "aac_160k"),
                _tc("ctr-encrypted-hls", "sq", "aac_160k"),
            ],
        )
        assert out is dl.StreamRefusal.DRM
        assert signed == []
