"""Tests for app/audio_tags.py — native tag write-back (mutates user files → HIGH risk).

Pure helpers (_rating_to_popm, _normalize_fields) run anywhere. The real
write→read round-trip uses FLAC (soundfile writes it, mutagen reads it back),
so it only runs where soundfile + numpy are installed.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import audio_tags  # noqa: E402
from app.ffmpeg_resolver import resolve_for_encoder  # noqa: E402

# --- pure helpers (no deps) -----------------------------------------------


def test_rating_to_popm_scale():
    f = audio_tags._rating_to_popm
    assert f(0) == 0
    assert f(1) == 1
    assert f(5) == 255
    assert f(3) == 128
    assert f(99) == 255  # clamped to 5
    assert f(-3) == 0  # clamped to 0
    assert f("bad") == 0  # non-int → 0, never raises


def test_normalize_fields_drops_none_and_unknown():
    out = audio_tags._normalize_fields({"title": "T", "boguskey": "x", "artist": None})
    # known alias kept, None dropped, unknown key dropped
    assert out.get("boguskey") is None
    assert "T" in out.values()
    assert all(v is not None for v in out.values())


def test_tag_fields_drop_what_no_file_tag_stores():
    assert audio_tags.tag_fields({"ColorID": 3}) == {}
    assert audio_tags.tag_fields({"ColorID": 3, "Rating": 4}) == {"rating": 4}


def test_one_lock_per_file_whatever_the_spelling(tmp_path):
    (tmp_path / "sub").mkdir()
    a = tmp_path / "a.mp3"
    assert audio_tags._file_key(a) == audio_tags._file_key(tmp_path / "sub" / ".." / "a.mp3")
    locks = audio_tags.FileWriteLocks([a, str(a), tmp_path / "sub" / ".." / "a.mp3", ""])
    assert len(locks._locks) == 1
    with locks, locks:  # re-entrant: a route holds it while write_tags takes it again
        pass


def test_write_tags_unsupported_and_missing(tmp_path):
    # unsupported extension → False (not a crash)
    p = tmp_path / "x.xyz"
    p.write_bytes(b"\x00")
    assert audio_tags.write_tags(str(p), {"title": "T"}) is False
    # missing file → False
    assert audio_tags.write_tags(str(tmp_path / "nope.flac"), {"title": "T"}) is False
    # empty updates + no artwork → no-op success
    assert audio_tags.write_tags(str(p), {}) is True


# --- real FLAC round-trip --------------------------------------------------


@pytest.mark.skipif(
    __import__("importlib").util.find_spec("soundfile") is None, reason="soundfile missing"
)
def test_flac_tag_roundtrip():
    import numpy as np
    import soundfile as sf
    from mutagen.flac import FLAC

    fd, path = tempfile.mkstemp(suffix=".flac")
    os.close(fd)
    try:
        sf.write(path, np.zeros(44100, dtype="float32"), 44100)  # 1s silent FLAC
        ok = audio_tags.write_tags(
            path, {"title": "Round Trip", "artist": "Tester", "bpm": "128.00"}
        )
        assert ok is True
        f = FLAC(path)
        # Vorbis comments are case-insensitive lists; check the values landed
        flat = {k.lower(): v for k, v in f.tags} if f.tags else {}
        assert flat.get("title") == "Round Trip"
        assert flat.get("artist") == "Tester"
    finally:
        os.unlink(path)


# --- MP4: key atom and cover type ------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 64
KEY_ATOM = "----:com.apple.iTunes:initialkey"


def _encode(path, codec):
    """A 1 s silent file made by the app's own ffmpeg; skips where the encoder is missing."""
    ffmpeg = resolve_for_encoder(codec)
    if not ffmpeg.available:
        pytest.skip(f"needs an ffmpeg with the {codec} encoder")
    source = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1"]
    cmd = [ffmpeg.binary, "-hide_banner", "-loglevel", "error", *source, "-c:a", codec]
    subprocess.run([*cmd, "-y", str(path)], check=True, timeout=60)
    return path


@pytest.mark.parametrize("codec", ["aac", "alac"])
def test_mp4_key_roundtrip(tmp_path, codec):
    from mutagen.mp4 import MP4

    path = _encode(tmp_path / f"{codec}.m4a", codec)
    assert audio_tags.write_tags(path, {"Title": "T", "Key": "8A"}, backup=False) is True
    tags = audio_tags.read_tags(path)
    assert (tags["title"], tags["key"]) == ("T", "8A")
    assert [bytes(v) for v in MP4(str(path))[KEY_ATOM]] == [b"8A"]

    # an edit of another field leaves the key alone, a new key replaces it
    assert audio_tags.write_tags(path, {"Title": "T2"}, backup=False) is True
    assert audio_tags.read_tags(path)["key"] == "8A"
    assert audio_tags.write_tags(path, {"Key": "F#m"}, backup=False) is True
    assert audio_tags.read_tags(path)["key"] == "F#m"

    # an empty key removes the atom
    assert audio_tags.write_tags(path, {"Key": ""}, backup=False) is True
    assert audio_tags.read_tags(path)["key"] == ""
    assert KEY_ATOM not in MP4(str(path))
    assert MP4(str(path)).info.length == pytest.approx(1.0, abs=0.1)


def test_mp4_key_replaces_another_spelling(tmp_path):
    from mutagen.mp4 import MP4

    path = _encode(tmp_path / "x.m4a", "alac")
    f = MP4(str(path))
    f["----:com.apple.iTunes:INITIALKEY"] = [b"1A"]
    f.save()
    assert audio_tags.write_tags(path, {"Key": "8A"}, backup=False) is True
    assert [k for k in MP4(str(path)) if k.lower() == KEY_ATOM.lower()] == [KEY_ATOM]


@pytest.mark.parametrize(
    ("name", "codec"),
    [("x.m4a", "alac"), ("x.flac", "flac"), ("x.aiff", "pcm_s16be"), ("x.mp3", "libmp3lame")],
)
@pytest.mark.parametrize(
    ("cover", "mime"), [(PNG, "image/png"), (JPEG, "image/jpeg")], ids=["png", "jpeg"]
)
def test_the_cover_is_labelled_as_what_it_is(tmp_path, name, codec, cover, mime):
    import mutagen
    from mutagen.mp4 import MP4Cover

    path = _encode(tmp_path / name, codec)
    assert audio_tags.write_tags(path, {}, artwork=cover, backup=False) is True
    assert audio_tags.read_artwork(path) == cover
    f = mutagen.File(str(path))
    if name.endswith(".m4a"):
        png = f["covr"][0].imageformat == MP4Cover.FORMAT_PNG
        assert png is (mime == "image/png")
    elif name.endswith(".flac"):
        assert f.pictures[0].mime == mime
    else:
        assert f.tags.getall("APIC")[0].mime == mime
