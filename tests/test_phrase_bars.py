"""Phrase length is in bars, and the phrase grid starts on a downbeat.

The UI offers "8 / 16 / 32 Bars" and both phrase routes document the value as
bars, but they handed it to `generate_phrase_cues`, which counts beats: a
"16 Bars" run put a memory cue every 4 bars (PC test on 5 library tracks: 45-65
cues per track instead of 11-17). And the grid started on the first PQTZ beat
even when Rekordbox's grid places that beat on 2-4 of a bar (42 of 400 real
tracks), so every cue of such a track sat on the same off-bar beat.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx

from app import anlz_cue_patch, main
from app.anlz_writer import build_dat

LIVE_DB_PATH = "X:/Rekordbox/master.db"
BEAT_S = 0.5
BEATS = [i * BEAT_S for i in range(128)]  # 32 bars


class _DB:
    loaded = True
    mode = "live"
    live_db_path = Path(LIVE_DB_PATH)

    def get_track_details(self, _tid):
        return {}  # no audio path -> no downbeat detection


class _DBWithAudio(_DB):
    def get_track_details(self, _tid):
        return {"path": "X:/t.mp3"}


def _post(url, json, headers):
    async def _go():
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(url, json=json, headers=headers)

    return asyncio.run(_go())


def _phrase_starts(cues):
    return [c["position_ms"] for c in cues if c["type"] == "phrase_start"]


def test_generate_route_reads_phrase_length_as_bars(monkeypatch, auth_token):
    monkeypatch.setattr(main, "db", _DB())
    monkeypatch.setattr(main, "extract_beats_from_db", lambda tid, dbp: list(BEATS))
    r = _post("/api/phrase/generate", json={"track_id": 7, "phrase_length": 16}, headers=auth_token)
    assert r.status_code == 200, r.text
    # 16 bars = 64 beats = 32 s at 120 BPM; was one cue every 16 beats (8 cues).
    assert _phrase_starts(r.json()["data"]["cues"]) == [0, 32000]


def test_generate_route_keeps_the_rekordbox_downbeat_unless_asked(monkeypatch, auth_token):
    # The loudest-of-8-beats guess may pick beat 3 of the bar (BEATS[2]); by
    # default the route must keep the grid on Rekordbox's first downbeat.
    calls = []

    def _guess(_path, beats):
        calls.append(len(beats))
        return beats[2]

    monkeypatch.setattr(main, "db", _DBWithAudio())
    monkeypatch.setattr(main, "extract_beats_from_db", lambda tid, dbp: list(BEATS))
    monkeypatch.setattr(main, "detect_first_downbeat", _guess)
    r = _post("/api/phrase/generate", json={"track_id": 7, "phrase_length": 16}, headers=auth_token)
    assert r.status_code == 200, r.text
    assert _phrase_starts(r.json()["data"]["cues"]) == [0, 32000]
    assert calls == []

    r = _post(
        "/api/phrase/generate",
        json={"track_id": 7, "phrase_length": 16, "align_downbeat": True},
        headers=auth_token,
    )
    assert r.status_code == 200, r.text
    assert calls == [len(BEATS)]


def test_batch_reads_phrase_length_as_bars(monkeypatch):
    written = {}

    def _commit(tid, cues, dbp, include_bar_markers=False, **_k):
        written[tid] = cues
        return {"written": len(cues)}

    monkeypatch.setattr(main, "extract_beats_from_db", lambda tid, dbp, **_k: list(BEATS))
    monkeypatch.setattr(main, "resolve_anlz_dirs", lambda ids, dbp: {})
    monkeypatch.setattr(main, "commit_phrase_cues", _commit)
    monkeypatch.setattr(main, "_live_master_db_path", lambda: Path(LIVE_DB_PATH))
    main._phrase_jobs["job-bars"] = {
        "status": "running",
        "total": 1,
        "done": 0,
        "succeeded": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
        "errors_truncated": False,
        "cancel_requested": False,
    }
    try:
        asyncio.run(
            main._run_phrase_batch(
                "job-bars", [{"id": 3, "title": "T", "path": ""}], 8, False, False
            )
        )
        assert main._phrase_jobs["job-bars"]["succeeded"] == 1
    finally:
        main._phrase_jobs.pop("job-bars", None)
        if main._phrase_batch_lock.locked():
            main._phrase_batch_lock.release()
    # 8 bars = 32 beats = 16 s apart.
    assert _phrase_starts(written[3]) == [0, 16000, 32000, 48000]


def _dat_with_grid(tmp_path, first_bar_pos):
    beats = [
        {"beat_number": (first_bar_pos - 1 + i) % 4 + 1, "tempo": 12000, "time_ms": 100 + i * 500}
        for i in range(12)
    ]
    data = build_dat("X:/t.mp3", beats, [0] * 400, [0] * 400, [0] * 100)
    (tmp_path / "ANLZ0000.DAT").write_bytes(data)


def test_beats_start_on_the_first_downbeat(tmp_path):
    # Grid starts on beat 3 of a bar: entries 0 and 1 (beats 3, 4) are dropped.
    _dat_with_grid(tmp_path, first_bar_pos=3)
    beats = anlz_cue_patch.read_beats_from_anlz(str(tmp_path))
    assert beats[0] == 1.1
    assert len(beats) == 10


def test_beats_of_a_grid_starting_on_a_downbeat_are_all_kept(tmp_path):
    _dat_with_grid(tmp_path, first_bar_pos=1)
    beats = anlz_cue_patch.read_beats_from_anlz(str(tmp_path))
    assert beats[0] == 0.1
    assert len(beats) == 12


def test_beats_of_a_grid_without_beat_numbers_are_all_kept(tmp_path):
    beats = [{"beat_number": 0, "tempo": 12000, "time_ms": 100 + i * 500} for i in range(12)]
    data = build_dat("X:/t.mp3", beats, [0] * 400, [0] * 400, [0] * 100)
    (tmp_path / "ANLZ0000.DAT").write_bytes(data)
    beats_s = anlz_cue_patch.read_beats_from_anlz(str(tmp_path))
    assert beats_s[0] == 0.1
    assert len(beats_s) == 12
