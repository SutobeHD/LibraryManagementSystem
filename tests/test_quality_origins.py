"""Lossy origins: a converted lossy file is never rated lossless (app/quality_audit/origins.py).

The audio files are built by hand (real AIFF / WAV / FLAC / MP4 containers with junk
audio), so tags, renames and replacements run through mutagen and the file system.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.quality_audit import origins, probe, scanner, store
from app.quality_audit.origins import Origin

MP3_320 = Origin("mp3", 320, "a.mp3")


@pytest.fixture
def qstore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "db" / "quality_audit.db"
    monkeypatch.setenv(store.ENV_DB_PATH, str(db_file))
    store.close()
    scanner.clear_caches()
    yield db_file
    store.close()


def _pcm(seed: int, frames: int = 30_000) -> bytes:
    import numpy as np

    rng = np.random.default_rng(seed)
    return rng.integers(-9000, 9000, size=(frames, 2), dtype=np.int16).astype(">i2").tobytes()


def _aiff(path: Path, seed: int = 1) -> Path:
    pcm = _pcm(seed)
    comm = struct.pack(">hIh", 2, len(pcm) // 4, 16) + bytes.fromhex("400eac44000000000000")
    ssnd = struct.pack(">II", 0, 0) + pcm
    body = b"AIFFCOMM" + struct.pack(">I", len(comm)) + comm
    body += b"SSND" + struct.pack(">I", len(ssnd)) + ssnd
    path.write_bytes(b"FORM" + struct.pack(">I", len(body)) + body)
    return path


def _tag(path: Path, title: str) -> None:
    """A tag write as the app does it: size and mtime change, the audio does not."""
    from mutagen.aiff import AIFF
    from mutagen.id3 import TIT2

    f = AIFF(str(path))
    if f.tags is None:
        f.add_tags()
    f.tags.add(TIT2(encoding=3, text=title))
    f.save()
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    scanner.clear_caches()


def _track(path: Path, tid: str = "7", **kw: Any) -> dict[str, Any]:
    return {"ID": tid, "Title": "T", "path": str(path), "TotalTime": 300, "Bitrate": 1411, **kw}


def _rate(*tracks: dict[str, Any]) -> list[dict[str, Any]]:
    scanner.clear_caches()
    return scanner.build_report(list(tracks))["rows"]


# ── audio identity ───────────────────────────────────────────────────────────


def _wav(audio: bytes, tags: bytes) -> bytes:
    fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16)
    body = b"WAVE" + fmt + b"data" + struct.pack("<I", len(audio)) + audio
    if tags:
        body += b"LIST" + struct.pack("<I", len(tags)) + tags
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _flac(audio: bytes, tags: bytes) -> bytes:
    info = b"\x00" + (34).to_bytes(3, "big") + b"\x11" * 34
    return b"fLaC" + info + b"\x84" + len(tags).to_bytes(3, "big") + tags + audio


def _mp4(audio: bytes, tags: bytes) -> bytes:
    def atom(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I4s", 8 + len(data), name) + data

    return atom(b"ftyp", b"M4A \x00\x00\x00\x00") + atom(b"moov", tags) + atom(b"mdat", audio)


def _mp3(audio: bytes, tags: bytes) -> bytes:
    n = len(tags)
    size = bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])
    id3v1 = b"TAG" + tags[:1] * 125 if tags else b""
    return (b"ID3\x03\x00\x00" + size + tags if tags else b"") + audio + id3v1


@pytest.mark.parametrize("build", [_wav, _flac, _mp4, _mp3])
def test_digest_ignores_tags_and_tells_other_audio(tmp_path: Path, build: Any) -> None:
    f = tmp_path / "x.bin"

    def digest(audio: bytes, tags: bytes) -> str | None:
        f.write_bytes(build(audio, tags))
        return origins.audio_digest(str(f))

    audio = b"\xff\xfb" + _pcm(1)
    plain = digest(audio, b"")
    assert plain and len(plain) == 32
    assert digest(audio, b"t" * 999) == digest(audio, b"u" * 4000) == plain
    assert digest(b"\xff\xfb" + _pcm(2), b"t" * 999) != plain  # same length, other audio
    assert digest(audio[:-4], b"") != plain


def test_digest_of_an_aiff_survives_mutagen_and_ape_is_cut(tmp_path: Path) -> None:
    f = _aiff(tmp_path / "a.aiff")
    before, size = origins.audio_digest(str(f)), f.stat().st_size
    _tag(f, "a title " * 400)
    assert f.stat().st_size != size
    assert origins.audio_digest(str(f)) == before

    audio = b"\xff\xfb" + _pcm(1)
    items = b"i" * 100
    foot = b"APETAGEX" + struct.pack("<IIII", 2000, len(items) + 32, 1, 0) + b"\x00" * 8
    (tmp_path / "x.mp3").write_bytes(audio + items + foot)
    (tmp_path / "y.mp3").write_bytes(audio)
    assert origins.audio_digest(str(tmp_path / "x.mp3")) == origins.audio_digest(
        str(tmp_path / "y.mp3")
    )
    assert origins.audio_digest(str(tmp_path / "gone.mp3")) is None


def test_worst_origin_is_the_lowest_tier_then_the_lowest_bitrate() -> None:
    low, mid, aac = Origin("mp3", 128), Origin("mp3", 320), Origin("aac", 256)
    assert origins.worst(None, mid, low, aac) is low
    assert origins.worst(aac, mid) is aac  # both B
    assert origins.worst(mid, Origin("mp3", None)).kbps is None  # unknown = D
    assert origins.worst(None, None) is None


# ── the report ───────────────────────────────────────────────────────────────


def test_converted_file_is_never_lossless_without_its_backup(qstore: Path, tmp_path: Path) -> None:
    f = _aiff(tmp_path / "a.aiff")
    assert _rate(_track(f))[0]["tier"] == "A"
    origins.record(str(f), "7", MP3_320)
    row = _rate(_track(f))[0]
    assert (row["tier"], row["source"]) == ("B", {"codec": "mp3", "kbps": 320})
    _tag(f, "new title")
    assert _rate(_track(f))[0]["tier"] == "B"
    g = f.with_name("Artist - Title.aiff")
    f.rename(g)
    assert _rate(_track(g))[0]["tier"] == "B"
    _tag(g, "tagged and renamed between two reports")
    h = f.with_name("again.aiff")
    g.rename(h)
    assert _rate(_track(h))[0]["tier"] == "B"


def test_purchased_file_is_not_taken_for_the_converted_one(qstore: Path, tmp_path: Path) -> None:
    f = _aiff(tmp_path / "a.aiff", seed=1)
    (tmp_path / "a.mp3.backup-20261218-100000").write_bytes(b"m" * 12_000_000)
    origins.record(str(f), "7", MP3_320)
    # same name, same length, other audio: the backup beside it does not claim it again
    _aiff(f, seed=2)
    for _ in range(2):
        assert _rate(_track(f))[0]["tier"] == "A"
    _tag(f, "x")
    assert _rate(_track(f))[0]["tier"] == "A"
    # the row relinked to another file: the track ID alone proves nothing
    g = _aiff(tmp_path / "purchased.aiff", seed=3)
    origins.record(str(f), "7", MP3_320)
    f.unlink()
    assert _rate(_track(g))[0]["tier"] == "A"


def test_backup_seen_once_is_remembered_after_its_deletion(qstore: Path, tmp_path: Path) -> None:
    f = _aiff(tmp_path / "a.aiff")
    backup = tmp_path / "a.m4a.backup-20260501-100000"
    backup.write_bytes(b"m" * 9_600_000)  # 300 s -> 256 kbps
    row = _rate(_track(f))[0]
    assert (row["tier"], row["source"]) == ("B", {"codec": "aac", "kbps": 256})
    backup.unlink()
    assert _rate(_track(f))[0]["tier"] == "B"
    _tag(f, "x")  # written without a digest: taken at its word
    assert _rate(_track(f))[0]["tier"] == "B"


def test_report_records_get_their_digest_after_the_response(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI

    from app.quality_audit import routes

    f = _aiff(tmp_path / "a.aiff")
    (tmp_path / "a.m4a.backup-20260501-100000").write_bytes(b"m" * 9_600_000)  # 256 kbps
    key, at_report = store.path_key(str(f)), []
    build = scanner.build_report

    def building(tracks: Any) -> dict[str, Any]:
        report = build(tracks)
        at_report.append(store.get_origin(key)["digest"])
        return report

    monkeypatch.setattr(scanner, "build_report", building)
    monkeypatch.setattr(routes, "db", SimpleNamespace(tracks={"7": _track(f)}))
    monkeypatch.setattr(routes, "_rekordbox_running", lambda: False)
    routes._invalidate_report()
    api = FastAPI()
    api.include_router(routes.router)

    async def get() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=api)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return (await c.get("/api/quality/report")).json()

    version = store.version()
    assert asyncio.run(get())["rows"][0]["tier"] == "B"
    assert at_report == [None]  # opening 2864 files would hold the report for ~30 s
    assert store.get_origin(key)["digest"] == origins.audio_digest(str(f))
    assert store.version() == version + 1  # the record; its digest changes no report
    assert origins.pin() == 0


def test_purchased_file_replaces_one_converted_before_the_records(
    qstore: Path, tmp_path: Path
) -> None:
    f = _aiff(tmp_path / "a.aiff", seed=1)
    (tmp_path / "a.m4a.backup-20260501-100000").write_bytes(b"m" * 9_600_000)
    assert _rate(_track(f))[0]["tier"] == "B"
    assert origins.pin() == 1
    # same track relinked to a purchased file, the converted one deleted
    g = _aiff(tmp_path / "purchased.aiff", seed=3)
    f.unlink()
    assert _rate(_track(g))[0]["tier"] == "A"
    # or bought under the old name
    _aiff(f, seed=2)
    assert _rate(_track(f))[0]["tier"] == "A"


def test_pin_skips_a_file_changed_since_its_record(qstore: Path, tmp_path: Path) -> None:
    f, gone = _aiff(tmp_path / "a.aiff"), _aiff(tmp_path / "gone.aiff", seed=4)
    for x in (f, gone):
        (tmp_path / f"{x.stem}.m4a.backup-20260501-100000").write_bytes(b"m" * 9_600_000)
    _rate(_track(f), _track(gone, tid="8"))
    _tag(f, "x")
    gone.unlink()
    assert origins.pin() == 0
    assert [r["digest"] for r in store.all_origins().values()] == [None, None]
    # held by another run: left to it
    _rate(_track(f))
    with origins._pin_lock:
        assert origins.pin() == 0
    assert origins.pin() == 1


@pytest.mark.parametrize("forget", [scanner.clear_caches, scanner._sig_cache.clear])
def test_file_replaced_before_its_record_got_a_digest_is_not_tied_to_it(
    qstore: Path, tmp_path: Path, forget: Callable[[], None]
) -> None:
    # The import page and the duplicate scan write records too, without the report's pin().
    # The app keeps a folder listing longer than a signature: it still names the backup.
    f = _aiff(tmp_path / "a.aiff", seed=1)
    backup = tmp_path / "a.m4a.backup-20260501-100000"
    backup.write_bytes(b"m" * 9_600_000)  # 256 kbps
    scanner.clear_caches()
    key = store.path_key(str(f))
    assert scanner.library_origins([_track(f)])[key].codec == "aac"
    written = store.get_origin(key)
    backup.unlink()
    pcm = _wav(_pcm(2, frames=50_000), b"")
    f.write_bytes(pcm)
    forget()
    report = scanner.build_report([_track(f)])
    assert report["rows"][0]["tier"] == "B"  # nothing to compare with: the careful side
    assert origins.pin() == 0  # but never settled with the new file's digest
    origins.settle(str(f), "7", probe.file_signature(str(f)), None)
    assert store.get_origin(key) == written
    assert written["digest"] is None


@pytest.mark.parametrize(
    ("folder", "stem"), [("Music.backup-2024", "t"), ("music", "t.backup-1"), ("m", "Ä.BACKUP-x")]
)
def test_backup_marker_in_the_folder_or_the_name(
    qstore: Path, tmp_path: Path, folder: str, stem: str
) -> None:
    (tmp_path / folder).mkdir()
    f = _aiff(tmp_path / folder / f"{stem}.aiff")
    original = f.with_name(f"{stem}.m4a.backup-20260501-100000")
    original.write_bytes(b"m" * 9_600_000)
    scanner.clear_caches()
    found = {store.path_key(str(f)): Origin("aac", 256, original.name)}
    assert scanner.library_origins([_track(f)]) == found
    assert _rate(_track(f))[0]["tier"] == "B"
    store.drop_origin(store.path_key(str(f)))
    assert origins.of_file(str(f)).codec == "aac"  # the converter's lookup


def test_alac_backup_is_no_lossy_origin(qstore: Path, tmp_path: Path) -> None:
    f = _aiff(tmp_path / "a.aiff")
    (tmp_path / "a.m4a.backup-20260501-100000").write_bytes(b"m" * 38_000_000)  # ~1013 kbps
    assert _rate(_track(f))[0]["tier"] == "A"
    assert store.all_origins() == {}


def test_digest_budget_used_up_keeps_the_record(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = _aiff(tmp_path / "a.aiff")
    origins.record(str(f), "7", MP3_320)
    stored = store.all_origins()
    _aiff(f, seed=2)
    monkeypatch.setattr(origins, "DIGEST_BUDGET_S", -1.0)
    assert _rate(_track(f))[0]["tier"] == "B"  # not checked: the careful side
    assert store.all_origins() == stored
    monkeypatch.setattr(origins, "DIGEST_BUDGET_S", 1.0)
    assert _rate(_track(f))[0]["tier"] == "A"


# ── the scan ─────────────────────────────────────────────────────────────────


def _measured(source: dict[str, Any] | None) -> dict[str, Any]:
    info = probe.ProbeInfo("pcm_s16be", "aiff", 44100, 2, 16, 1411, 300.0)
    decode = {"decoded_s": 300.0, "sample_rate": 44100, "channels": 2, "samples": 13_230_000}
    return {
        "probe": info.to_dict(),
        "source": source,
        "encoder": None,
        "decode": {**decode, "error_lines": 0, "returncode": 0, "frames_profile": 2000},
        "profile": None,
        "analysis": None,
        "elapsed_ms": 1,
    }


def _scan(track: dict[str, Any], source: dict[str, Any] | None, mp: pytest.MonkeyPatch) -> str:
    mp.setattr(scanner, "measure_file", lambda *a, **k: _measured(source))
    scanner.clear_caches()
    job = scanner.ScanJob(track["ID"], track["path"])
    return scanner.scan_one(job, True, probe.DirListingCache(), lambda: False)


def test_scan_pins_the_original_it_measured(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = _aiff(tmp_path / "a.aiff")
    backup = tmp_path / "a.mp3.backup-20260501-100000"
    backup.write_bytes(b"m" * 12_500_000)
    _rate(_track(f))  # estimated by size: 333 kbps, no digest
    key = store.path_key(str(f))
    assert store.get_origin(key)["kbps"] == 333 and store.get_origin(key)["digest"] is None
    mp3 = probe.ProbeInfo("mp3", "mp3", 44100, 2, None, 320, 300.0)
    source = {"name": backup.name, "probe": mp3.to_dict()}
    assert _scan(_track(f), source, monkeypatch) == "measured"
    row = store.get_origin(key)
    assert (row["kbps"], row["digest"]) == (320, origins.audio_digest(str(f)))

    # the backup deleted, a tag written, measured again: still the MP3's tier
    backup.unlink()
    _tag(f, "x")
    assert _scan(_track(f), None, monkeypatch) == "measured"
    rated = _rate(_track(f))[0]
    assert rated["measured"] and rated["tier"] == "B" and "converted" not in rated["reasons"]
    assert rated["source"] == {"codec": "mp3", "kbps": 320}

    # other audio under the same name: the scan's find beside it no longer counts
    _aiff(f, seed=2)
    assert _scan(_track(f), source, monkeypatch) == "measured"
    assert store.get_measurement(key)["source"] is None
    assert _rate(_track(f))[0]["tier"] == "A"


def test_measurement_of_an_older_version_gives_the_origin(qstore: Path, tmp_path: Path) -> None:
    f = _aiff(tmp_path / "a.aiff")
    rec, sig = _measured(None), probe.file_signature(str(f))
    aac = probe.ProbeInfo("aac", "mp4", 44100, 2, None, 128, 300.0)
    store.put_measurement(
        store.path_key(str(f)),
        size=sig[0],
        mtime_ns=sig[1],
        measure_version=scanner.MEASURE_VERSION,
        elapsed_ms=1,
        probe=rec["probe"],
        source={"name": "a.m4a.backup-1", "probe": aac.to_dict()},
        encoder=None,
        decode=rec["decode"],
        profile=None,
        analysis_version=scanner.ANALYSIS_VERSION,
        analysis=None,
    )
    assert _rate(_track(f))[0]["tier"] == "C"
    assert store.get_origin(store.path_key(str(f)))["kbps"] == 128


# ── the converter ────────────────────────────────────────────────────────────


def _probes(mp: pytest.MonkeyPatch, **by_ext: tuple[str, int]) -> None:
    def fake(path: str) -> probe.ProbeInfo:
        codec, kbps = by_ext[Path(path.split(".backup-")[0]).suffix.lstrip(".")]
        return probe.ProbeInfo(codec, None, 44100, 2, 16, kbps, 300.0)

    mp.setattr(probe, "ffprobe", fake)


def test_origin_is_inherited_along_a_chain(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _probes(monkeypatch, mp3=("mp3", 128), aiff=("pcm_s16be", 1411), m4a=("aac", 256))
    src = tmp_path / "a.mp3"
    src.write_bytes(b"mp3")
    first = origins.of_file(str(src))
    assert first == Origin("mp3", 128, "a.mp3")
    aiff = _aiff(tmp_path / "a.aiff")
    assert origins.of_file(str(aiff)) is None  # a lossless file of unknown history
    origins.record(str(aiff), "7", first)
    assert origins.of_file(str(aiff)) == first
    # MP3 320 made from that AIFF: its own 320 is not what limits it
    _probes(monkeypatch, mp3=("mp3", 320))
    origins.record(str(src), "7", first)
    assert origins.of_file(str(src)).kbps == 128
    assert _rate(_track(src, Bitrate=320))[0]["tier"] == "D"


def test_origin_of_a_file_converted_before_comes_from_its_backup(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _probes(monkeypatch, aiff=("pcm_s16be", 1411), m4a=("aac", 256))
    f = _aiff(tmp_path / "a.aiff")
    (tmp_path / "a.m4a.backup-20260501-100000").write_bytes(b"m")
    assert origins.of_file(str(f)) == Origin("aac", 256, "a.m4a.backup-20260501-100000")


def test_unreadable_lossy_source_counts_as_unknown_not_as_lossless(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = probe.ProbeInfo(None, None, None, None, None, None, None, error="Invalid data")
    monkeypatch.setattr(probe, "ffprobe", lambda _p: broken)
    f = tmp_path / "a.m4a"
    f.write_bytes(b"junk")
    origin = origins.of_file(str(f))
    assert origin == Origin("aac", None, "a.m4a") and origin.tier == "D"


def test_record_without_origin_drops_an_old_one_and_never_raises(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = _aiff(tmp_path / "a.aiff")
    origins.record(str(f), "7", MP3_320)
    origins.record(str(f), "7", None)  # a FLAC converted to the same name
    assert store.all_origins() == {}
    origins.record(str(f), "7", MP3_320)
    origins.forget(str(f))
    assert store.all_origins() == {}

    def locked(*_a: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "put_origins", locked)
    monkeypatch.setattr(store, "get_origin", locked)
    monkeypatch.setattr(store, "all_origins", locked)
    origins.record(str(f), "7", MP3_320)
    assert origins.limiting_kbps() == {}


def test_limiting_kbps_lists_mp3_and_other_low_origins(qstore: Path, tmp_path: Path) -> None:
    lossy = {
        "mp3_320": Origin("mp3", 320),
        "aac_128": Origin("aac", 128),  # C
        "opus_64": Origin("opus", 64),  # D
        "aac_256": Origin("aac", 256),  # B: no low quality
        "unknown": Origin("aac", None),
    }
    for seed, (name, origin) in enumerate(lossy.items()):
        origins.record(str(_aiff(tmp_path / f"{name}.aiff", seed=seed)), None, origin)
    listed = {Path(k).stem: kbps for k, kbps in origins.limiting_kbps().items()}
    assert listed == {"mp3_320": 320, "aac_128": 128, "opus_64": 64}
