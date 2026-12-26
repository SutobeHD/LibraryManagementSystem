"""Upgrade finder: name match, search in a folder with real audio, decisions, routes.

The audio is generated (noise with and without an MP3 step), so "really better" is known:
a WAV from the master is, a WAV made from the 128 kbps MP3 is not.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi import FastAPI

from app.auth import require_session
from app.quality_audit import (
    probe,
    routes,
    scanner,
    store,
    upgrade_match,
    upgrade_routes,
    upgrade_store,
    upgrades,
)

sf = pytest.importorskip("soundfile")

SR = 44100
SECONDS = 12.0
EXTENSIONS = frozenset({".mp3", ".wav", ".flac", ".aiff"})


# ── names ────────────────────────────────────────────────────────────────────


def _match(track: tuple[str, str], file: tuple[str, str]) -> upgrade_match.Match | None:
    """(artist, title) of the track and of the file."""
    return upgrade_match.match(
        upgrade_match.parse(track[1], track[0]), upgrade_match.parse(file[1], file[0])
    )


@pytest.mark.parametrize(
    ("track", "file"),
    [
        (("Alpha", "Night Drive"), ("alpha", "NIGHT DRIVE")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive (Original Mix)")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive (Original Mix) [Drumcode]")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive [DC123]")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive [Free Download]")),
        (("Alpha", "Night Drive (feat. Bo)"), ("Alpha, Bo", "Night Drive ft. Bo")),
        (("Alpha", "Night Drive (Extended Mix)"), ("Alpha", "Night Drive - Extended Mix")),
        (("Alpha", "Night Drive (Extended Mix)"), ("Alpha", "Night Drive Extended Mix")),
        (("Alpha", "Night Drive (Radio Edit)"), ("Alpha", "Night Drive (Radio Mix)")),
        (("Alpha", "Night Drive (Cé Remix)"), ("Alpha", "Night_Drive (Ce Remix)")),
        (
            ("Alpha", "Night Drive (feat. Bo) [Extended Mix]"),
            ("Alpha", "Night Drive ft. Bo Extended Mix"),
        ),
        (("Alpha", "Night Drive (Extended Mix)"), ("Alpha", "Night Drive Extended Mix ft. Bo")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive feat. Bo Original Mix")),
        (("Alpha", "Night Drive (feat. Clean Bo 182)"), ("Alpha", "Night Drive ft. Clean Bo 182")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive (2019)")),
        (("Above & Beyond", "Sun 7"), ("Above and Beyond", "Sun 7")),
        (("Alpha", "Night Drive"), ("", "Alpha - Night Drive")),
        (("Alpha", "Night Drive"), ("01", "Alpha - Night Drive")),
        (("Alpha", "Night Drive"), ("Alpha", "Alpha - Night Drive")),
    ],
)
def test_the_same_recording_is_recognised(track: tuple[str, str], file: tuple[str, str]) -> None:
    for a, b in ((track, file), (file, track)):
        found = _match(a, b)
        assert found is not None and found.doubts == ()
        assert found.score >= 0.65


@pytest.mark.parametrize(
    ("track", "file"),
    [
        (("Alpha", "Tides (Radio Edit)"), ("Alpha", "Tides (Extended Mix)")),
        (("Alpha", "Tides"), ("Alpha", "Tides (Extended Mix)")),
        (("Alpha", "Tides"), ("Alpha", "Tides - Radio Edit")),
        (("Alpha", "Tides"), ("Alpha", "Tides (Bo Remix)")),
        (("Alpha", "Tides (Bo Remix)"), ("Alpha", "Tides (Cy Remix)")),
        (("Alpha", "Tides (Bo Remix)"), ("Alpha", "Tides (Bo Extended Remix)")),
        (("Alpha", "Tides (Extended Mix)"), ("Alpha", "Tides (Extended Remix)")),
        (("Alpha", "Tides"), ("Alpha", "Tides (Live)")),
        (("Alpha", "Tides"), ("Alpha", "Tides [Live]")),
        (("Alpha", "Tides"), ("Alpha", "Tides (2019 Remaster)")),
        (("Alpha", "Tides Part 1"), ("Alpha", "Tides Part 2")),
        (("Alpha", "Tides 1"), ("Alpha", "Tides 2")),
        # A version behind an unbracketed or bracketed credit.
        (("Alpha", "Night Drive"), ("", "Alpha - Night Drive ft. Bo Instrumental")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive feat. Bo Acapella")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive feat. Bo Live")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive feat. Bo Part 2")),
        (("Alpha", "Night Drive ft. Bo Part 1"), ("Alpha", "Night Drive ft. Bo Part 2")),
        (("Alpha", "Night Drive"), ("Alpha", "Night Drive ft. Bo Extended Mix")),
        (("Alpha", "Night Drive ft. Bo"), ("Alpha", "Night Drive (feat. Bo Instrumental)")),
        (("Alpha", "Tides"), ("Alpha", "Tides [Vocal]")),
        (("Alpha", "Tides"), ("Alpha", "Tides (with vocals)")),
        (("Alpha", "Tides"), ("Alpha", "Tides [Instrumentals]")),
        (("Alpha", "Tides"), ("Alpha", "Shores")),
        (("Alpha", "Tides"), ("Omega", "Tides")),
        (("Alpha", "Tides"), ("Alphabet", "Tides")),
        (("Alpha", "Dancing with Strangers"), ("Alpha", "Dancing with Myself")),
        (("", "Tides of March"), ("Omega", "Tides of Marsh")),
        (("Alpha", ""), ("Alpha", "")),
    ],
)
def test_another_recording_is_not_matched(track: tuple[str, str], file: tuple[str, str]) -> None:
    assert _match(track, file) is None
    assert _match(file, track) is None


@pytest.mark.parametrize(
    ("track", "file", "doubt"),
    [
        (("Alpha", "Endless Horizons"), ("Alpha", "Endles Horizons"), upgrade_match.DOUBT_TITLE),
        (("Paul Kalkbrenner", "Sky"), ("Paul Kalkbrener", "Sky"), upgrade_match.DOUBT_ARTIST),
        # Two ARTIST tags in the file: Rekordbox joins them, the tag reader takes the first.
        (("Marlo Hoff DJ Dada", "Tides"), ("Marlo Hoff", "Tides"), upgrade_match.DOUBT_ARTIST),
        (("Alpha", "Tides"), ("", "Tides"), upgrade_match.DOUBT_NO_ARTIST),
    ],
)
def test_a_similar_name_is_a_doubt(
    track: tuple[str, str], file: tuple[str, str], doubt: str
) -> None:
    found = _match(track, file)
    assert found is not None and found.doubts == (doubt,)


# ── search with real audio ───────────────────────────────────────────────────


needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe") and "MP3" in sf.available_formats()),
    reason="ffmpeg on PATH and libsndfile with MP3 needed",
)


def _noise(seed: int, seconds: float = SECONDS) -> np.ndarray:
    """Full-band stereo noise: nothing above 16 kHz is missing in the master."""
    return np.random.default_rng(seed).normal(0.0, 0.12, (int(SR * seconds), 2)).clip(-0.9, 0.9)


def _wav(path: Path, seed: int, seconds: float = SECONDS) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, _noise(seed, seconds), SR, subtype="PCM_16")
    return path


def _mp3(path: Path, seed: int) -> Path:
    """MP3 with constant 128 kbps (libsndfile's scale: 0 = 320, 1 = 32 kbps)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    level = (320 - 128) / (320 - 32)
    sf.write(
        path,
        _noise(seed),
        SR,
        format="MP3",
        bitrate_mode="CONSTANT",
        compression_level=level,
    )
    return path


def _as_wav(src: Path, dst: Path) -> Path:
    """The fake upgrade: a lossy file in a lossless container."""
    audio, rate = sf.read(src)
    sf.write(dst, audio, rate, subtype="PCM_16")
    return dst


def _track(tid: str, artist: str, title: str, path: Path, seconds: int = 12) -> dict[str, Any]:
    return {
        "ID": tid,
        "Title": title,
        "Artist": artist,
        "TotalTime": seconds,
        "path": str(path),
        "Bitrate": 128,
        "SampleRate": SR,
    }


@pytest.fixture
def qstore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "quality_audit.db"))
    store.close()
    scanner.clear_caches()
    monkeypatch.setattr(upgrades, "finder", upgrades.UpgradeScanner())
    yield tmp_path
    upgrades.finder.stop()
    upgrades.finder.wait(600)
    store.close()


def _search(
    folder: Path, tracks: list[dict[str, Any]], track_ids: frozenset[str] | None = None
) -> dict[str, Any]:
    upgrades.finder.start(upgrades.Request(folder, EXTENSIONS, tracks, track_ids))
    assert upgrades.finder.wait(600)
    status = upgrades.finder.status()
    assert status["state"] == "finished", status
    assert status["last_error"] is None, status
    return status


def _found(**filters: Any) -> list[dict[str, Any]]:
    return upgrade_store.find(**filters)[1]


@needs_ffmpeg
def test_only_the_really_better_file_is_offered(qstore: Path) -> None:
    """The master is an upgrade; a WAV of the MP3, another version, the file itself are not."""
    lib, folder = qstore / "lib", qstore / "new"
    own = _mp3(lib / "1.mp3", 1)
    fake_src = _mp3(lib / "2.mp3", 2)
    radio = _mp3(lib / "3.mp3", 3)
    inside = _mp3(folder / "Eps - Self.mp3", 5)
    tracks = [
        _track("1", "Alpha", "Night Drive", own),
        _track("2", "Beta", "Glass", fake_src),
        _track("3", "Gamma", "Tides (Radio Edit)", radio),
        _track("4", "Delta", "Embers", lib / "gone.wav"),
        _track("5", "Eps", "Self", inside),
        _track("6", "Zeta", "Longer", _mp3(lib / "6.mp3", 6)),
    ]
    good = _wav(folder / "Alpha - Night Drive (Original Mix).wav", 1)
    _as_wav(fake_src, folder / "Beta - Glass.wav")
    _wav(folder / "sub" / "Gamma - Tides (Extended Mix).wav", 3)
    missing = _wav(folder / "Delta - Embers.wav", 4)
    _wav(folder / "Zeta - Longer.wav", 6, SECONDS + 1.6)
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in qstore.rglob("*.*3")}

    status = _search(folder, tracks)

    rows = {r["track_id"]: r for r in _found()}
    assert set(rows) == {"1", "4"}
    assert rows["1"]["path"] == str(good.resolve())
    assert (rows["1"]["verdict"], rows["1"]["current_tier"], rows["1"]["tier"]) == (
        "upgrade",
        "D",
        "A",
    )
    assert abs(rows["1"]["delta_s"]) < 0.2 and rows["1"]["facts"]["doubts"] == []
    assert rows["4"]["path"] == str(missing.resolve())
    assert rows["4"]["verdict"] == "upgrade" and rows["4"]["track_size"] is None
    assert status["files"] == 6 and status["targets"] == 6
    # Track 5's own file pairs with nothing, track 3's other version is not even measured.
    assert status["pairs"] == 4 and status["measured"] == 4
    assert (status["upgrade"], status["not_better"], status["other_length"]) == (2, 1, 1)
    # The tracks were measured by the audit, the candidates did not enter its report.
    assert store.count_measurements() == 3  # tracks 1, 2, 6
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before}

    assert _search(folder, tracks)["cached"] == 4
    assert len(_found()) == 2


@needs_ffmpeg
def test_a_recorded_lossy_origin_caps_the_candidate(qstore: Path) -> None:
    """A full-band WAV the converter made from an MP3 128: only the record tells."""
    from app.quality_audit import origins

    track = _track("1", "Alpha", "Night Drive", _mp3(qstore / "lib" / "1.mp3", 1))
    wav = _wav(qstore / "new" / "Alpha - Night Drive.wav", 1)
    origins.record(str(wav.resolve()), None, origins.Origin("mp3", 128, "x.mp3"))
    assert _search(qstore / "new", [track])["not_better"] == 1
    assert _found() == []


@needs_ffmpeg
def test_a_dull_rolloff_is_doubtful(qstore: Path) -> None:
    """Lossless container that fades out below 16 kHz, no hard edge: the audit does not rate it."""
    track = _track("1", "Alpha", "Night Drive", _mp3(qstore / "lib" / "1.mp3", 1))
    wav = _wav(qstore / "new" / "Alpha - Night Drive.wav", 1)
    spectrum = np.fft.rfft(_noise(1), axis=0)
    hz = np.fft.rfftfreq(int(SR * SECONDS), 1 / SR)
    fade = 10 ** (np.interp(hz, [4000, 18000], [0, -90]) / 20)
    soft = np.fft.irfft(spectrum * fade[:, None], int(SR * SECONDS), axis=0)
    sf.write(wav, soft, SR, subtype="PCM_16")
    _search(qstore / "new", [track])
    (row,) = _found()
    assert row["verdict"] == "doubtful" and row["facts"]["doubts"] == [upgrades.DOUBT_ROLLOFF]


# ── search with stubbed measurements ─────────────────────────────────────────


def _record(path: str, seconds: float = SECONDS) -> dict[str, Any]:
    """Measurement by file name: ``.mp3`` = 128 kbps with a 16 kHz edge, else full band."""
    lossy = path.endswith(".mp3")
    return {
        "probe": probe.ProbeInfo(
            codec="mp3" if lossy else "pcm_s16le",
            container="mp3" if lossy else "wav",
            sample_rate=SR,
            channels=2,
            bits=None if lossy else 16,
            bitrate_kbps=128 if lossy else 1411,
            duration_s=seconds,
            error=None,
        ).to_dict(),
        "source": None,
        "encoder": None,
        "decode": {
            "decoded_s": seconds,
            "error_lines": 0,
            "sample_rate": SR,
            "channels": 2,
            "frames_profile": 500,
            "clip_samples": 0,
            "samples": int(SR * seconds),
            "side_ratio_db": -6.0,
        },
        "profile": None,
        "analysis": {
            "cutoff_hz": 16000.0 if lossy else 22000.0,
            "hard_edge": lossy,
            "method": "step" if lossy else "level",
        },
        "elapsed_ms": 1,
    }


@pytest.fixture
def stubbed(qstore: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """One D track with a better file in ``new``; files are dummies, only their stat counts."""
    monkeypatch.setattr(scanner, "measure_file", lambda p, listing, stop=None: _record(p))
    monkeypatch.setattr(upgrades.origins, "of_file", lambda p: None)
    lib, new = qstore / "lib", qstore / "new"
    lib.mkdir()
    new.mkdir()
    (lib / "1.mp3").write_bytes(b"old")
    (new / "Alpha - Night Drive.wav").write_bytes(b"better")
    return SimpleNamespace(
        root=qstore,
        new=new,
        better=new / "Alpha - Night Drive.wav",
        tracks=[_track("1", "Alpha", "Night Drive", lib / "1.mp3")],
    )


@pytest.mark.parametrize(
    ("codec", "kbps", "edge_hz", "verdict", "doubts"),
    [
        # Made from the track's own MP3 or its equal: C by spectrum, D by bitrate.
        ("pcm_s16le", 1411, 17200.0, None, None),
        ("mp3", 320, 17200.0, None, None),
        # Made from a better lossy file than the track is.
        ("pcm_s16le", 1411, 18600.0, "doubtful", [upgrades.DOUBT_CONVERTED]),
        # A real 192 with the same lowpass, or a re-encode: the file cannot tell.
        ("mp3", 192, 17200.0, "doubtful", [upgrades.DOUBT_SAME_EDGE]),
        ("mp3", 320, 20200.0, "upgrade", []),
    ],
)
def test_a_lossy_file_must_reach_higher_than_the_track(
    stubbed: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    codec: str,
    kbps: int,
    edge_hz: float,
    verdict: str | None,
    doubts: list[str] | None,
) -> None:
    def measure(path: str, listing: Any, stop: Any = None) -> dict[str, Any]:
        rec = _record(path)
        rec["analysis"] = {"cutoff_hz": 17000.0, "hard_edge": True, "method": "step"}
        if "new" in Path(path).parts:
            rec["probe"].update(codec=codec, bitrate_kbps=kbps)
            rec["analysis"]["cutoff_hz"] = edge_hz
        return rec

    monkeypatch.setattr(scanner, "measure_file", measure)
    if codec == "mp3":
        stubbed.better.rename(stubbed.better.with_suffix(".mp3"))
    _search(stubbed.new, stubbed.tracks)
    found = [(r["verdict"], r["facts"]["doubts"]) for r in _found()]
    assert found == ([] if verdict is None else [(verdict, doubts)])


def test_a_decision_survives_a_rescan_of_the_same_finding(stubbed: SimpleNamespace) -> None:
    _search(stubbed.new, stubbed.tracks)
    (row,) = _found()
    assert upgrade_store.decide(row["id"], "rejected")
    _search(stubbed.new, stubbed.tracks)
    (again,) = _found()
    assert (again["id"], again["state"]) == (row["id"], "rejected")
    # Rekordbox gave the ID to another track: that one was never rejected.
    upgrade_store.save(
        {
            **{k: again[k] for k in upgrade_store._WRITTEN},
            "track_id": "1",
            "path_key": again["path_key"],
            "track_path": "elsewhere.mp3",
            "track_name": "Omega - Other",
        }
    )
    assert _found()[0]["state"] == "open" and _found()[0]["decided_at"] is None


def test_an_accepted_file_that_was_replaced_is_open_again(stubbed: SimpleNamespace) -> None:
    _search(stubbed.new, stubbed.tracks)
    (row,) = _found()
    upgrade_store.decide(row["id"], "accepted")
    _search(stubbed.new, stubbed.tracks)
    assert _found()[0]["state"] == "accepted"
    stubbed.better.write_bytes(b"other content")
    _search(stubbed.new, stubbed.tracks)
    (again,) = _found()
    assert (again["id"], again["state"], again["decided_at"]) == (row["id"], "open", None)
    # Turned down is the recording: new tags in the file do not ask again.
    upgrade_store.decide(row["id"], "rejected")
    stubbed.better.write_bytes(b"other content, new tags")
    _search(stubbed.new, stubbed.tracks)
    assert _found()[0]["state"] == "rejected"


def test_an_open_finding_goes_with_its_file_a_decided_one_stays(stubbed: SimpleNamespace) -> None:
    second = stubbed.new / "Alpha - Night Drive (Original Mix).wav"
    second.write_bytes(b"too")
    _search(stubbed.new, stubbed.tracks)
    rows = {Path(r["path"]).name: r for r in _found()}
    assert len(rows) == 2
    upgrade_store.decide(rows[second.name]["id"], "accepted")
    second.unlink()
    stubbed.better.unlink()
    other = stubbed.root / "other"
    other.mkdir()
    _search(other, stubbed.tracks)  # another folder says nothing about this one
    assert len(_found()) == 2
    _search(stubbed.new, stubbed.tracks, frozenset({"99"}))  # nor does a scan of another track
    assert len(_found()) == 2
    _search(stubbed.new, stubbed.tracks)
    assert [Path(r["path"]).name for r in _found()] == [second.name]


def test_a_failed_tool_keeps_the_older_finding(
    stubbed: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _search(stubbed.new, stubbed.tracks)
    os.utime(stubbed.better, ns=(1, 1))  # its measurement is out of date

    def broken(p: str, listing: Any, stop: Any = None) -> None:
        raise scanner.ToolFailure("ffmpeg-start:")

    monkeypatch.setattr(scanner, "measure_file", broken)
    upgrades.finder.start(upgrades.Request(stubbed.new, EXTENSIONS, stubbed.tracks))
    assert upgrades.finder.wait(600)
    status = upgrades.finder.status()
    assert (status["failed"], status["last_error"]) == (1, "ToolFailure")
    assert len(_found()) == 1


def test_the_track_itself_replaced_ends_the_finding(stubbed: SimpleNamespace) -> None:
    _search(stubbed.new, stubbed.tracks)
    stubbed.tracks[0]["path"] = str(stubbed.better)
    _search(stubbed.new, stubbed.tracks)
    assert _found() == []


def test_accepting_one_file_reopens_the_other(stubbed: SimpleNamespace) -> None:
    (stubbed.new / "Alpha - Night Drive (Original Mix).wav").write_bytes(b"too")
    _search(stubbed.new, stubbed.tracks)
    first, second = _found()
    upgrade_store.decide(first["id"], "accepted")
    upgrade_store.decide(second["id"], "accepted")
    assert {r["id"]: r["state"] for r in _found()} == {
        first["id"]: "open",
        second["id"]: "accepted",
    }
    assert upgrade_store.counts()["upgrade"] == {"open": 1, "accepted": 1, "rejected": 0}


def test_the_length_sorts_out_before_measuring() -> None:
    def file(seconds: float | None) -> upgrades.AudioFile:
        name = upgrade_match.parse("Night Drive", "Alpha")
        return upgrades.AudioFile(f"{seconds}.wav", "Night Drive", "Alpha", name, seconds)

    def target(tid: str, seconds: float) -> upgrades.Target:
        name = upgrade_match.parse("Night Drive", "Alpha")
        return upgrades.Target(tid, f"{tid}.mp3", "", "", "D", name, seconds, {})

    targets = [target("long", 360), target("short", 200), target("unknown", 0)]
    assert upgrades.pair(targets, [file(201.5), file(300.0), file(None)]) == 6
    hits = {t.track_id: [f.header_s for f, _ in t.matches] for t in targets}
    assert hits == {"short": [201.5, None], "long": [None], "unknown": [201.5, 300.0, None]}


def test_a_link_out_of_the_folder_is_not_followed(tmp_path: Path) -> None:
    outside, folder = tmp_path / "outside", tmp_path / "in"
    outside.mkdir()
    (folder / ".hidden").mkdir(parents=True)
    for p in (outside / "a.wav", folder / "b.WAV", folder / ".hidden" / "c.wav", folder / "d.txt"):
        p.write_bytes(b"x")
    try:
        (folder / "link").symlink_to(outside, target_is_directory=True)
        (folder / "e.wav").symlink_to(outside / "a.wav")
    except OSError:
        pytest.skip("no right to create links here")
    files, truncated = upgrades.walk_audio(folder, EXTENSIONS)
    assert [Path(f).name for f in files] == ["b.WAV"] and not truncated


def test_a_link_to_a_sibling_does_not_hide_it(tmp_path: Path) -> None:
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "x.wav").write_bytes(b"x")
    try:
        (tmp_path / "a").symlink_to(tmp_path / "b", target_is_directory=True)
    except OSError:
        pytest.skip("no right to create links here")
    files, _ = upgrades.walk_audio(tmp_path, EXTENSIONS)
    assert [Path(f).relative_to(tmp_path.resolve()).as_posix() for f in files] == ["b/x.wav"]


# ── routes ───────────────────────────────────────────────────────────────────


@pytest.fixture
def api(stubbed: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(routes, "db", SimpleNamespace(tracks={t["ID"]: t for t in stubbed.tracks}))
    monkeypatch.setattr(
        upgrade_routes, "_audio_rules", lambda: ([stubbed.root.resolve()], EXTENSIONS)
    )
    app = FastAPI()
    app.include_router(upgrade_routes.router)
    app.dependency_overrides[require_session] = lambda: None
    return app


def _call(api: FastAPI, talk: Callable[[httpx.AsyncClient], Any]) -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=api)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            await talk(c)

    asyncio.run(run())


BASE = "/api/quality/upgrades"


def test_routes_scan_list_decide(api: FastAPI, stubbed: SimpleNamespace) -> None:
    async def talk(c: httpx.AsyncClient) -> None:
        r = await c.post(f"{BASE}/scan", json={"folder": str(stubbed.new)})
        assert r.status_code == 200, r.text
        assert upgrades.finder.wait(600)
        assert (await c.get(f"{BASE}/status")).json()["upgrade"] == 1

        body = (await c.get(BASE)).json()
        (row,) = body["rows"]
        assert body["total"] == 1 and body["counts"]["upgrade"]["open"] == 1
        assert row["exists"] and row["track_in_library"]
        assert not row["changed"] and not row["track_changed"]
        assert (await c.get(BASE, params={"verdict": "doubtful"})).json()["total"] == 0

        url = f"{BASE}/{row['id']}/decision"
        before = stubbed.better.read_bytes(), Path(stubbed.tracks[0]["path"]).read_bytes()
        r = await c.post(url, json={"decision": "accept"})
        assert r.status_code == 200 and r.json()["state"] == "accepted" and r.json()["decided_at"]
        assert before == (
            stubbed.better.read_bytes(),
            Path(stubbed.tracks[0]["path"]).read_bytes(),
        )
        assert (await c.get(BASE, params={"state": "open"})).json()["total"] == 0
        assert (await c.post(url, json={"decision": "reopen"})).json()["state"] == "open"
        assert (await c.post(url, json={"decision": "swap"})).status_code == 422
        r = await c.post(f"{BASE}/999/decision", json={"decision": "reject"})
        assert r.status_code == 404

        stubbed.better.write_bytes(b"other content")
        assert (await c.post(url, json={"decision": "accept"})).status_code == 409
        stubbed.better.unlink()
        assert not (await c.get(BASE)).json()["rows"][0]["exists"]
        assert (await c.post(url, json={"decision": "accept"})).status_code == 409
        assert (await c.post(url, json={"decision": "reject"})).json()["state"] == "rejected"

    _call(api, talk)


def test_accept_needs_the_track_the_file_was_found_for(
    api: FastAPI, stubbed: SimpleNamespace
) -> None:
    _search(stubbed.new, stubbed.tracks)
    (row,) = _found()
    url = f"{BASE}/{row['id']}/decision"
    track = stubbed.tracks[0]
    own_path = track["path"]

    async def talk(c: httpx.AsyncClient) -> None:
        # Moved or retagged: still the same track.
        track["path"] = str(stubbed.root / "lib" / "moved.mp3")
        assert (await c.post(url, json={"decision": "accept"})).status_code == 200
        track.update(path=own_path, Title="Night Drive 2")
        assert (await c.post(url, json={"decision": "accept"})).status_code == 200
        assert (await c.post(url, json={"decision": "reopen"})).status_code == 200
        # Rekordbox gave the ID to another track.
        track.update(path=str(stubbed.root / "lib" / "9.mp3"), Artist="Omega", Title="Other")
        r = await c.post(url, json={"decision": "accept"})
        assert r.status_code == 409 and "track changed" in r.json()["detail"]
        assert _found()[0]["state"] == "open"
        assert (await c.post(url, json={"decision": "reject"})).status_code == 200

    _call(api, talk)


def test_the_folder_must_lie_in_an_allowed_root(api: FastAPI, stubbed: SimpleNamespace) -> None:
    root = stubbed.root
    sibling = root.with_name(root.name + "x")  # a string prefix of the root is not inside it

    async def talk(c: httpx.AsyncClient) -> None:
        for folder, status in (
            (str(sibling), 403),
            (str(root.parent), 403),
            (str(root / "new" / ".." / ".."), 403),
            (str(root / "nothing"), 404),
            (str(stubbed.better), 404),
            ("new", 400),
            ("", 422),
        ):
            r = await c.post(f"{BASE}/scan", json={"folder": folder})
            assert r.status_code == status, folder
        assert (await c.get(f"{BASE}/status")).json()["state"] == "idle"

    _call(api, talk)


def test_one_scan_at_a_time_and_it_can_be_stopped(
    api: FastAPI, stubbed: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = threading.Event()

    def slow(p: str, listing: Any, stop: Callable[[], bool]) -> dict[str, Any] | None:
        reached.set()
        while not stop():
            threading.Event().wait(0.01)
        return None

    monkeypatch.setattr(scanner, "measure_file", slow)

    async def talk(c: httpx.AsyncClient) -> None:
        body = {"folder": str(stubbed.new)}
        assert (await c.post(f"{BASE}/scan", json=body)).status_code == 200
        assert reached.wait(600)
        assert (await c.post(f"{BASE}/scan", json=body)).status_code == 409
        assert (await c.post(f"{BASE}/stop")).json()["state"] == "stopping"
        assert upgrades.finder.wait(600)
        assert (await c.get(f"{BASE}/status")).json()["state"] == "stopped"

    _call(api, talk)
    assert _found() == []


def test_every_route_of_the_app_needs_the_session() -> None:
    from app.main import app

    async def talk(c: httpx.AsyncClient) -> None:
        for method, url in (
            ("GET", BASE),
            ("GET", f"{BASE}/status"),
            ("POST", f"{BASE}/scan"),
            ("POST", f"{BASE}/stop"),
            ("POST", f"{BASE}/1/decision"),
        ):
            r = await c.request(method, url, json={} if method == "POST" else None)
            assert r.status_code == 401, url

    _call(app, talk)
