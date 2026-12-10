"""T7: a SoundCloud download end to end under each download-format setting.

``_do_download`` runs for real — save path, ffmpeg encode, SoundCloud tag overlay,
SHA-256, registry SQL — with only the network and the analysis thread stubbed. The
"download" is a tagged 16-bit WAV (an original upload); it needs an ffmpeg with the
PCM encoder and skips without one.
"""

from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

import pytest

from app import audio_tags, download_registry
from app import soundcloud_downloader as dl
from app.ffmpeg_resolver import ResolvedFfmpeg, resolve_for_encoder
from app.services import SettingsManager

SC_COVER = b"\xff\xd8\xff\xe0" + b"sc-cover" * 64 + b"\xff\xd9"
UPLOAD_COVER = b"\xff\xd8\xff\xe0" + b"upload-cover" * 32 + b"\xff\xd9"
SC_META = {
    "title": "E2E Title",
    "user": {"username": "E2E Artist"},
    "genre": "House",
    "created_at": "2024-05-01T00:00:00Z",
    "permalink_url": "https://soundcloud.com/e2e/title",
    "artwork_url": "https://i1.sndcdn.com/artworks-x-large.jpg",
    "publisher_metadata": {},
}


def _write_upload(path: Path) -> None:
    """2 s of 16-bit stereo sine as WAV, with the uploader's own tags + cover."""
    rate = 44100
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(rate * 2):
            s = int(12000 * math.sin(2 * math.pi * 440 * i / rate))
            frames += struct.pack("<hh", s, s)
        w.writeframes(bytes(frames))
    assert audio_tags.write_tags(
        path, {"Title": "upload", "BPM": "124", "Key": "5A"}, artwork=UPLOAD_COVER, backup=False
    )


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    if not resolve_for_encoder("pcm_s16le").available:
        pytest.skip("needs an ffmpeg with the pcm_s16le encoder")
    monkeypatch.setattr(dl, "MUSIC_DIR", tmp_path / "music")
    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
    download_registry.init_registry()
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(SettingsManager, "CONFIG", settings)

    upload = tmp_path / "rbpro_sc_upload.wav"
    monkeypatch.setattr(
        dl,
        "_resolve_stream_via_transcodings",
        lambda *_a, **_kw: {"url": "https://cf-media.sndcdn.com/x", "protocol": "progressive"},
    )

    def stream(_url, _token):
        _write_upload(upload)
        return upload

    monkeypatch.setattr(dl, "_stream_file_to_temp", stream)
    monkeypatch.setattr(dl, "_fetch_sc_metadata", lambda *_a: SC_META)
    monkeypatch.setattr(dl, "_fetch_artwork_bytes", lambda _url: SC_COVER)
    monkeypatch.setattr(dl, "_recognize_download", lambda _meta: None)

    def run(fmt: str | None) -> tuple[dict, dict]:
        settings.write_text(json.dumps({"sc_download_format": fmt}), encoding="utf-8")
        downloader = dl.SoundCloudDownloader()
        monkeypatch.setattr(downloader, "_trigger_analysis_async", lambda *_a, **_kw: None)
        download_registry.register_download(
            sc_track_id="777", title="E2E Title", artist="E2E Artist", status="downloading"
        )
        downloader.tasks["t1"] = {"id": "t1", "sc_track_id": "777", "stage_history": []}
        downloader._do_download(
            task_id="t1",
            sc_track_id="777",
            sc_permalink_url=SC_META["permalink_url"],
            title="E2E Title",
            artist="E2E Artist",
            duration_ms=2000,
            downloadable=True,
            auth_token=None,
            sc_playlist_title=None,
            on_complete=None,
        )
        assert not upload.exists()  # moved into the library folder, never left in temp
        return downloader.tasks["t1"], download_registry.get_record("777") or {}

    return run


def test_the_default_aiff_download_carries_tags_cover_and_badge(pipeline) -> None:
    task, row = pipeline("aiff")

    final = Path(row["file_path"])
    assert final.suffix == ".aiff" and final.read_bytes()[:4] == b"FORM"
    assert not final.with_suffix(".wav").exists()
    assert (task["format_source"], task["format_target"], task["format_result"]) == (
        "WAV",
        "aiff",
        "AIFF",
    )
    assert "Converting" in [s["stage"] for s in task["stage_history"]]
    assert (row["status"], row["file_format"]) == ("downloaded", "aiff")
    assert row["sha256_hash"] == download_registry.compute_sha256(final)
    tags = audio_tags.read_tags(final)
    # SoundCloud's fields win; the upload's own BPM/key survive the encode.
    assert (tags["title"], tags["artist"], tags["genre"], tags["year"]) == (
        "E2E Title",
        "E2E Artist",
        "House",
        "2024",
    )
    assert tags["comment"] == SC_META["permalink_url"]
    assert (tags["bpm"], tags["key"]) == ("124", "5A")
    assert audio_tags.read_artwork(final) == SC_COVER


@pytest.mark.parametrize("stored", ["original", "auto", None])
def test_original_keeps_the_served_file(pipeline, stored) -> None:
    task, row = pipeline(stored)

    final = Path(row["file_path"])
    assert final.suffix == ".wav"
    assert (task["format_source"], task["format_target"], task["format_result"]) == (
        "WAV",
        "original",
        "WAV",
    )
    assert "Converting" not in [s["stage"] for s in task["stage_history"]]
    assert row["file_format"] == "wav"


def test_a_failed_convert_keeps_the_download_and_shows_it(pipeline, monkeypatch) -> None:
    monkeypatch.setattr(
        dl, "resolve_for_encoder", lambda enc: ResolvedFfmpeg(available=False, reason="none")
    )

    task, row = pipeline("aiff")

    final = Path(row["file_path"])
    assert final.suffix == ".wav" and final.is_file()
    assert (task["format_target"], task["format_result"]) == ("aiff", "WAV")
    assert row["status"] == "downloaded"
