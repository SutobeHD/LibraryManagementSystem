"""MP3/FLAC exports of the Studio follow the timeline, and no export replaces a file.

The backend render glued the cuts together: a gap between two regions, a region's gain or
speed and the volume steps of a ``.rbep`` were in the WAV (rendered in the browser) but not
in the MP3 or FLAC. And "Edit.mp3" exported twice was one file, the second one.

Tones and ffmpeg are real; files live under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import subprocess
import threading
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from app import ffmpeg_resolver, main, services, timeline_render
from app.main import ALLOWED_AUDIO_ROOTS, app

SR = 44100
SRC_S = 6


class _XmlLibrary:
    mode = "xml"

    def __init__(self) -> None:
        self.tracks: dict[str, dict[str, Any]] = {}

    def add_track(self, track_data: dict[str, Any]) -> str:
        self.tracks[track_data["TrackID"]] = track_data
        return track_data["TrackID"]

    def save(self) -> bool:
        return True


@pytest.fixture
def exports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    found = ffmpeg_resolver.resolve_for_encoder("pcm_s16le")
    if not found.available:
        pytest.skip(f"no ffmpeg: {found.reason}")
    monkeypatch.setattr(services, "FFMPEG_BIN", found.binary)
    monkeypatch.setattr(timeline_render, "FFMPEG_BIN", found.binary)
    folder = tmp_path / "exports"
    folder.mkdir()
    monkeypatch.setattr(services, "EXPORT_DIR", folder)
    lib = _XmlLibrary()
    monkeypatch.setattr(services, "db", lib)
    monkeypatch.setattr(main, "db", lib)
    return folder


@pytest.fixture
def source(tmp_path: Path) -> Iterator[Path]:
    """Six seconds at a quarter of full scale: noise left, a 441 Hz sine right."""
    root = (tmp_path / "music").resolve()
    root.mkdir()
    n = SRC_S * SR
    left = np.random.default_rng(1).uniform(-0.25, 0.25, n)
    right = 0.25 * np.sin(2 * np.pi * 441 * np.arange(n) / SR)
    _write(root / "src.wav", np.stack([left, right], axis=1))
    ALLOWED_AUDIO_ROOTS.append(root)
    try:
        yield root / "src.wav"
    finally:
        with contextlib.suppress(ValueError):
            ALLOWED_AUDIO_ROOTS.remove(root)


def _write(path: Path, audio: np.ndarray) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(SR)
        out.writeframes(np.rint(audio * 32767).astype("<i2").tobytes())


def _read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as f:
        assert (f.getnchannels(), f.getsampwidth(), f.getframerate()) == (2, 2, SR)
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").reshape(-1, 2).astype(int)


def _post(
    source: Path, headers: dict[str, str], cuts: list[dict[str, Any]], **extra: Any
) -> httpx.Response:
    body = {
        "source_path": str(source),
        "filename": "src",
        "cuts": cuts,
        "output_name": "Edit.wav",
        **extra,
    }

    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post("/api/audio/render", json=body, headers=headers)

    return asyncio.run(_go())


def _render(*args: Any, **extra: Any) -> dict[str, Any]:
    r = _post(*args, **extra)
    assert r.status_code == 200, r.text
    return r.json()


# --- timeline -----------------------------------------------------------------------


def test_a_gap_is_silence_of_its_exact_length(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    cuts = [
        {"start": 1.0, "end": 2.5, "timeline_start": 0.0, "duration": 1.5},
        {"start": 4.0, "end": 5.0, "timeline_start": 2.25, "duration": 1.0},
    ]
    _render(source, auth_token, cuts)

    src, out = _read(source), _read(exports / "Edit.wav")
    assert len(out) == round(3.25 * SR)
    a, b = round(1.5 * SR), round(2.25 * SR)
    assert np.array_equal(out[:a], src[SR : SR + a])
    assert not out[a:b].any()
    assert np.array_equal(out[b:], src[4 * SR : 5 * SR])
    [row] = services.db.tracks.values()
    assert row["TotalTime"] == "3"  # the gap counts


def test_region_gain_and_volume_steps_set_the_level(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    cuts = [
        {"start": 0.0, "end": 2.0, "timeline_start": 0.0, "gain": 0.5},
        {"start": 2.0, "end": 4.0, "timeline_start": 2.0},
    ]
    volume = [  # out of order, and one above the 0..2 the browser clamps to
        {"start_sec": 3.0, "vol": 9.0},
        {"start_sec": 1.0, "vol": 0.5},
        {"start_sec": 2.5, "vol": 0.0},
    ]
    _render(source, auth_token, cuts, volume=volume)

    src, out = _read(source)[: 4 * SR], _read(exports / "Edit.wav")
    factor = np.repeat([0.5, 0.25, 0.5, 0.0, 2.0], [SR, SR, SR // 2, SR // 2, SR])
    assert np.abs(out - src * factor[:, None]).max() <= 1


@pytest.mark.parametrize("seconds", [10, 400, 600, 4 * 3600])
def test_fades_are_linear_at_any_length(seconds: int) -> None:
    total = seconds * SR
    steps = np.arange(SR) / SR
    first = timeline_render._fade(0, SR, total, True, True)
    last = timeline_render._fade(total - SR, SR, total, True, True)
    assert first.dtype == last.dtype == np.float32
    assert np.allclose(first[:, 0], steps, atol=1e-6)
    assert np.allclose(last[:, 0], 1 - steps, atol=1e-6)


def test_fades_follow_the_edit_not_its_regions(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    cuts = [
        {"start": 0.0, "end": 1.5, "timeline_start": 0.0, "duration": 1.5},
        {"start": 3.0, "end": 4.5, "timeline_start": 2.0, "duration": 1.5},
    ]
    _render(source, auth_token, cuts, fade_in=True, fade_out=True)

    src, out = _read(source), _read(exports / "Edit.wav")
    assert len(out) == round(3.5 * SR)
    ramp = np.arange(SR)[:, None] / SR
    half = SR // 2
    # 16-bit decode and one rounding: at most one step off
    assert np.abs(out[:SR] - src[:SR] * ramp).max() <= 1
    assert np.array_equal(out[SR : SR + half], src[SR : SR + half])
    assert np.array_equal(out[2 * SR : 2 * SR + half], src[3 * SR : 3 * SR + half])
    a = 3 * SR + half
    assert np.abs(out[-SR:] - src[a : a + SR] * (1 - ramp)).max() <= 1


@pytest.mark.parametrize("duration", [1.0, 4.0])
def test_speed_changes_the_length_and_the_pitch(
    exports: Path, source: Path, auth_token: dict[str, str], duration: float
) -> None:
    _render(source, auth_token, [{"start": 1.0, "end": 3.0, "duration": duration}])

    out = _read(exports / "Edit.wav")
    assert len(out) == round(duration * SR)
    peak = np.abs(np.fft.rfft(out[:, 1])).argmax() / duration
    assert peak == pytest.approx(441 * 2.0 / duration, abs=1 / duration)
    # Position, not only pitch: the frame at t plays the source at 1 s + t * speed
    want = 0.25 * 32767 * np.sin(2 * np.pi * 441 * (1 + np.arange(len(out)) / SR * 2 / duration))
    assert np.abs(out[:, 1] - want).max() < 25


def test_overlapping_regions_are_summed_and_clipped(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    cuts = [
        {"start": 0.0, "end": 2.0, "timeline_start": 0.0, "gain": 3.0},
        {"start": 1.0, "end": 2.0, "timeline_start": 1.0, "gain": 3.0},
    ]
    _render(source, auth_token, cuts)

    src, out = _read(source), _read(exports / "Edit.wav")
    want = src[: 2 * SR] * np.repeat([3, 6], SR)[:, None]
    assert np.abs(want).max() > 40000  # 16 bit would wrap around here
    assert np.abs(out - np.clip(want, -32768, 32767)).max() <= 1


def test_a_region_past_the_end_of_the_source_is_silent_there(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    for i, extra in enumerate([{}, {"duration": 1.5}]):
        cut = {"start": SRC_S - 1.0, "end": SRC_S + 2.0, "timeline_start": 0.0, **extra}
        _render(source, auth_token, [cut], output_name=f"end{i}.wav")
    plain, fast = _read(exports / "end0.wav"), _read(exports / "end1.wav")
    assert (len(plain), len(fast)) == (3 * SR, round(1.5 * SR))
    assert plain[:SR].any() and not plain[SR:].any()
    assert fast[: SR // 2].any() and not fast[SR // 2 + 1 :].any()


def test_regions_on_uneven_times_leave_no_seam(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    """Beat positions are no whole frames; touching regions play as one piece."""
    beat = 60 / 128.3
    cuts = [
        {"start": i * beat, "end": (i + 1) * beat, "timeline_start": i * beat, "duration": beat}
        for i in range(12)
    ]
    _render(source, auth_token, cuts)
    out = _read(exports / "Edit.wav")
    assert abs(len(out) - 12 * beat * SR) < 1
    # The last frame may lie behind the last region's rounded end
    assert np.array_equal(out[:-1], _read(source)[: len(out) - 1])


def test_flac_and_mp3_carry_the_same_edit_as_wav(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    sf = pytest.importorskip("soundfile")
    pytest.importorskip("lameenc")
    cuts = [
        {"start": 0.0, "end": 1.0, "timeline_start": 0.0, "gain": 0.5},
        {"start": 1.0, "end": 2.0, "timeline_start": 1.5},
    ]
    for ext in ("wav", "flac", "mp3"):
        _render(source, auth_token, cuts, output_name=f"Edit.{ext}")
    out = _read(exports / "Edit.wav")
    flac, _ = sf.read(exports / "Edit.flac", dtype="int16")
    assert np.array_equal(flac, out)
    mp3, _ = sf.read(exports / "Edit.mp3")
    assert 0 <= len(mp3) - len(out) < 4 * 1152  # encoder delay and padding
    assert np.abs(mp3[round(1.1 * SR) : round(1.45 * SR)]).max() < 0.01
    assert sorted(p.name for p in exports.iterdir()) == ["Edit.flac", "Edit.mp3", "Edit.wav"]


# --- requests without timeline fields -------------------------------------------------


@pytest.mark.parametrize("volume", [None, []])
def test_plain_cuts_are_joined_as_before(
    exports: Path, source: Path, auth_token: dict[str, str], volume: list | None
) -> None:
    cuts = [{"start": 4.0, "end": 5.0, "timeline_start": None}, {"start": 1.0, "end": 1.5}]
    extra = {} if volume is None else {"volume": volume}
    _render(source, auth_token, cuts, **extra)
    src = _read(source)
    want = np.concatenate([src[4 * SR : 5 * SR], src[SR : SR + SR // 2]])
    assert np.array_equal(_read(exports / "Edit.wav"), want)


def test_delete_and_insert_cuts_work_as_before(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    cuts = [
        {"type": "delete", "start": 1.0, "end": 5.0},
        {"type": "insert", "start": 2.0, "end": 3.0, "insertAt": 1.0, "src": str(source)},
    ]
    _render(source, auth_token, cuts)
    src = _read(source)
    want = np.concatenate([src[:SR], src[2 * SR : 3 * SR], src[5 * SR :]])
    assert np.array_equal(_read(exports / "Edit.wav"), want)


# --- refused values -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cut", "says"),
    [
        ({"start": 0, "end": 1, "timeline_start": -1}, "timeline_start must be between"),
        ({"start": 0, "end": 1, "duration": -0.1}, "duration must be between"),
        ({"start": 0, "end": 1, "gain": -1}, "gain must be between"),
        ({"start": -1, "end": 1, "gain": 1}, "start must be between"),
        ({"start": 0, "gain": 1}, "end must be a number"),
        ({"start": 0, "end": 1, "timeline_start": 4 * 3600}, "longer than 4 hours"),
        ({"start": 0, "end": 1, "duration": 0}, "no region with a length"),
        ({"type": "delete", "start": 0, "end": 1, "gain": 1}, "insert and delete"),
    ],
)
def test_bad_values_are_refused_with_a_reason(
    exports: Path, source: Path, auth_token: dict[str, str], cut: dict[str, Any], says: str
) -> None:
    r = _post(source, auth_token, [cut])
    assert r.status_code == 400, r.text
    assert says in r.json()["detail"]
    assert list(exports.iterdir()) == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_values_that_are_no_finite_numbers_are_refused(bad: float) -> None:
    good = {"start": 0.0, "end": 1.0, "timeline_start": 0.0, "duration": 1.0, "gain": 1.0}
    for key in good:
        with pytest.raises(ValueError, match=key):
            timeline_render.build_plan([{**good, key: bad}], [], "x.wav")
    with pytest.raises(ValueError, match="start_sec"):
        timeline_render.build_plan([good], [{"start_sec": bad, "vol": 1.0}], "x.wav")


# --- names and leftovers ----------------------------------------------------------------


def test_an_existing_file_is_never_replaced(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    # "Edit_concat.wav" was the name of the intermediate WAV of every "Edit.flac"
    for name in ("Edit #1.flac", "Edit #1_concat.wav"):
        (exports / name).write_bytes(b"mine")
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in exports.iterdir()}

    cuts = [{"start": 0.0, "end": 1.0}]
    names = [
        _render(source, auth_token, cuts, output_name="Edit #1.flac")["filename"] for _ in range(2)
    ]

    assert names == ["Edit #1 (2).flac", "Edit #1 (3).flac"]
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in before} == before
    rows = services.db.tracks.values()
    assert [(r["Title"], Path(r["path"]).name) for r in rows] == [
        ("Edit #1 (2)", names[0]),
        ("Edit #1 (3)", names[1]),
    ]


def test_download_url_leads_to_the_real_file(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    (exports / "A#1 50%.wav").write_bytes(b"mine")
    cuts = [{"start": 0.0, "end": 1.0}]
    body = _render(source, auth_token, cuts, output_name="A#1 50%.wav")
    assert body["filename"] == "A#1 50% (2).wav"
    assert body["download_url"] == "/exports/A%231%2050%25%20%282%29.wav"


def test_a_name_whose_track_is_still_in_the_library_is_not_reused(
    exports: Path, source: Path, auth_token: dict[str, str]
) -> None:
    """The user deleted the file, the row (length, cues) stayed."""
    cuts = [{"start": 0.0, "end": 1.0}]
    _render(source, auth_token, cuts)
    (exports / "Edit.wav").unlink()
    assert _render(source, auth_token, cuts)["filename"] == "Edit (2).wav"
    assert not (exports / "Edit.wav").exists()


def test_exports_that_end_together_get_their_own_names(tmp_path: Path) -> None:
    n = 8
    parts = [tmp_path / f"part{i}" for i in range(n)]
    for i, part in enumerate(parts):
        part.write_text(str(i))
    barrier, got = threading.Barrier(n), []

    def _go(part: Path) -> None:
        barrier.wait()
        got.append(timeline_render.publish(part, tmp_path / "Edit.mp3"))

    threads = [threading.Thread(target=_go, args=(p,)) for p in parts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(p.name for p in got) == sorted(
        ["Edit.mp3", *(f"Edit ({i}).mp3" for i in range(2, n + 1))]
    )
    assert sorted(p.read_text() for p in got) == [str(i) for i in range(n)]


@pytest.mark.parametrize("timeline", [False, True])
@pytest.mark.parametrize("how", ["error", "timeout"])
def test_a_failed_render_leaves_nothing_behind(
    exports: Path,
    source: Path,
    auth_token: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    timeline: bool,
    how: str,
) -> None:
    real = subprocess.run
    timeouts = []

    def _fails(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess:
        timeouts.append(kw.get("timeout"))
        if "-t" not in cmd:
            return real(cmd, **kw)
        Path(cmd[-1]).write_bytes(b"half")
        if how == "timeout":
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="broken")

    monkeypatch.setattr(subprocess, "run", _fails)
    cut = {"start": 0.0, "end": 1.0, **({"timeline_start": 0.0} if timeline else {})}
    answer = _post(source, auth_token, [cut])
    assert answer.status_code == 500
    if how == "timeout":
        assert "FFmpeg took too long and was stopped after" in answer.text
        assert "-map" not in answer.text  # not the raw command line
    assert list(exports.iterdir()) == []
    assert services.db.tracks == {}
    assert timeouts and all(timeouts)


def test_a_failed_move_gives_the_name_back(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        timeline_render.publish(tmp_path / "missing", tmp_path / "Edit.mp3")
    assert list(tmp_path.iterdir()) == []
