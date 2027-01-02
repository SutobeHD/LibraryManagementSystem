"""Metadata-fixer routes (T2 scan + CSV, T6 apply / revert / runs / jobs — app/main.py).

The engines are covered by ``test_metadata_fixer_{detector,applier,schema}.py``; this
file asserts the HTTP contract on top of them:

* every route is behind ``Depends(require_session)``;
* scan, CSV, runs and job polls write nothing — not the library, not the undo log;
* apply writes only the reviewed findings, re-checked against the live row, composes
  several fixes of one track, holds ``db_lock`` per write, and journals a run the
  revert route replays;
* the "I reviewed N tracks" gate: more than 50 tracks need ``reviewed`` == N;
* 409 while Rekordbox runs, while another fixer job runs, and for a selection that
  changed since the scan; artist-merge runs are neither listed nor revertable here;
* a run is only reverted in the library it was made in, also when another one is opened
  while the job runs.

``main.db`` is a fake library (a real one on small XML files where an import takes part), tag
writes are stubbed, the undo log is a throwaway file.
"""

from __future__ import annotations

import asyncio
import io
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import main
from app.database import RekordboxDB, _db_write_lock, db_lock
from app.main import app
from app.metadata_fixer import applier, service
from app.metadata_fixer import schema as fixer_log
from app.xml_upload import InvalidLibraryXml
from tests.conftest import TEST_SESSION_TOKEN

_LOOP: asyncio.AbstractEventLoop | None = None


class _Library:
    """The slice of ``RekordboxDB`` the fixer routes use; the cache dict is live."""

    def __init__(self, rows: dict[str, tuple[str, str]]) -> None:
        self.loaded = True
        self.mode = "live"
        self.library_path = Path("master.db")
        self.replaced_count = 0
        self.after_write: Callable[[], None] = lambda: None
        self.tracks = {
            tid: {"ID": tid, "Title": title, "Artist": artist, "path": None}
            for tid, (title, artist) in rows.items()
        }
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.tracks.values())

    def get_track_details(self, tid: str) -> dict[str, Any] | None:
        return self.tracks.get(tid)

    def update_tracks_metadata(self, ids: list[str], updates: dict[str, Any]) -> bool:
        for tid in ids:
            self.writes.append((tid, dict(updates)))
            self.tracks[tid].update(updates)
        self.after_write()
        return True

    def open(self, mode: str, path: str, tracks: dict[str, dict[str, Any]]) -> None:
        """Another library (or this one again) is opened: same ids, its own rows."""
        self.mode, self.library_path, self.tracks = mode, Path(path), tracks


ROWS = {
    "1": ("01 - Intro", "Jack"),
    "2": ("Daft Punk - One More Time", "Daft Punk"),
    "3": ("01 - Don’t Stop", "X"),  # noqa: RUF001 — two fixes of one field
    "4": ("Levels (feat. Ne-Yo)", "Avicii"),  # flag-only rule 2
    "5": ("Clean Title", "Clean Artist"),
    "6": ("01 - =SUM(1)", "Formula"),
}


def _request(method: str, url: str, *, json: Any = None, auth: bool = True) -> httpx.Response:
    headers = {"Authorization": f"Bearer {TEST_SESSION_TOKEN}"} if auth else {}

    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.request(method, url, json=json, headers=headers)

    assert _LOOP is not None
    return _LOOP.run_until_complete(_go())


@pytest.fixture(scope="module", autouse=True)
def _event_loop():
    global _LOOP
    _LOOP = asyncio.new_event_loop()
    yield _LOOP
    _LOOP.close()
    _LOOP = None


def _close_conn() -> None:
    conn = getattr(fixer_log._local, "conn", None)
    if conn is not None:
        conn.close()
        del fixer_log._local.conn


@pytest.fixture(scope="module", autouse=True)
def _undo_log(tmp_path_factory):
    """One throwaway undo log per module: job threads open their own connections."""
    mp = pytest.MonkeyPatch()
    tmp = tmp_path_factory.mktemp("metadata_fixer_routes")
    mp.setattr(fixer_log, "_db_path", lambda: tmp / "metadata_fixer_log.db")
    _close_conn()
    yield tmp / "metadata_fixer_log.db"
    _close_conn()
    mp.undo()


@pytest.fixture(autouse=True)
def _clean_log():
    if fixer_log.db_exists():
        fixer_log.init_db()
        conn = fixer_log._connect()
        with fixer_log._write_lock:
            conn.executescript("DELETE FROM mutations; DELETE FROM runs;")
            conn.commit()
    yield


@pytest.fixture(autouse=True)
def library(monkeypatch) -> _Library:
    lib = _Library(ROWS)
    monkeypatch.setattr(main, "db", lib)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    monkeypatch.setattr(
        main.SettingsManager, "load", staticmethod(lambda: {"write_tags_to_files": False})
    )
    return lib


@pytest.fixture(autouse=True)
def lock_calls(monkeypatch) -> dict[str, int]:
    calls = {"n": 0}

    @contextmanager
    def _counting():
        calls["n"] += 1
        yield

    monkeypatch.setattr(applier, "_db_lock", _counting)
    monkeypatch.setattr(applier, "_write_tags", lambda src, updates: False)
    return calls


def _wait(job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        res = _request("GET", f"/api/metadata-fixer/jobs/{job_id}")
        assert res.status_code == 200, res.text
        job = res.json()["data"]
        if job["status"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish")


def _scan() -> dict[str, Any]:
    res = _request("GET", "/api/metadata-fixer/scan")
    assert res.status_code == 200, res.text
    return res.json()


def _items(report: dict[str, Any], *track_ids: str) -> list[dict[str, Any]]:
    return [
        {"track_id": m["track_id"], "rule_id": m["rule_id"], "before": m["before"]}
        for m in report["matches"]
        if m["track_id"] in track_ids and m["applicable"]
    ]


def _log_rows() -> tuple[int, int]:
    if not fixer_log.db_exists():
        return (0, 0)
    conn = fixer_log._connect()
    runs = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    muts = conn.execute("SELECT COUNT(*) FROM mutations").fetchone()[0]
    return runs, muts


# --------------------------------------------------------------------------- auth

ROUTES = [
    ("GET", "/api/metadata-fixer/scan", None),
    ("GET", "/api/metadata-fixer/scan.csv", None),
    ("POST", "/api/metadata-fixer/apply", {"items": []}),
    ("POST", "/api/metadata-fixer/revert", {"run_id": "x"}),
    ("GET", "/api/metadata-fixer/runs", None),
    ("GET", "/api/metadata-fixer/jobs/x", None),
]


@pytest.mark.parametrize(("method", "url", "body"), ROUTES)
def test_every_route_requires_session(method, url, body, library) -> None:
    res = _request(method, url, json=body, auth=False)
    assert res.status_code == 401
    assert library.writes == []


# --------------------------------------------------------------------------- scan


def test_scan_reports_findings_and_writes_nothing(library) -> None:
    report = _scan()
    assert report["tracks_scanned"] == len(ROWS)
    by_key = {m["key"]: m for m in report["matches"]}
    assert by_key["1:4"]["suggested"] == {"title": "Intro"}
    assert by_key["2:7"]["suggested"] == {"title": "One More Time"}
    assert by_key["4:2"]["applicable"] is False  # flag only
    assert {r["rule_id"]: r["count"] for r in report["rules"]}[4] == 3
    assert report["write_tags"] is False
    assert report["review_gate_tracks"] == service.REVIEW_GATE_TRACKS
    # reads leave everything as it was
    _request("GET", "/api/metadata-fixer/runs")
    assert library.writes == []
    assert _log_rows() == (0, 0)


def test_scan_rule_filter_and_bad_filter(library) -> None:
    res = _request("GET", "/api/metadata-fixer/scan?rules=7")
    assert {m["rule_id"] for m in res.json()["matches"]} == {7}
    assert _request("GET", "/api/metadata-fixer/scan?rules=x").status_code == 400


def test_scan_csv_lists_changed_fields_and_defuses_formulas(library) -> None:
    res = _request("GET", "/api/metadata-fixer/scan.csv")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")
    assert "attachment" in res.headers["content-disposition"]
    text = res.content.decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0].startswith("track_id,rule_id,rule,applicable,field")
    assert any(
        line.startswith("1,4,track_number_prefix,yes,title,01 - Intro,Intro") for line in lines
    )
    assert "'=SUM(1)" in text  # a spreadsheet would run "=SUM(1)" as a formula
    assert library.writes == []


def test_scan_400_before_the_library_is_loaded(library) -> None:
    library.loaded = False
    assert _request("GET", "/api/metadata-fixer/scan").status_code == 400


# --------------------------------------------------------------------------- apply / revert


def test_apply_then_revert_round_trip(library, lock_calls) -> None:
    report = _scan()
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "1", "2")})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["total"] == 2
    assert data["write_tags"] is False
    job = _wait(data["job_id"])
    assert job["status"] == "done", job
    result = job["result"]
    assert result["applied"] == 2
    assert library.tracks["1"]["Title"] == "Intro"
    assert library.tracks["2"]["Title"] == "One More Time"
    assert lock_calls["n"] == 2  # db_lock held once per master.db write
    assert library.tracks["5"]["Title"] == "Clean Title"  # nothing unselected touched

    runs = _request("GET", "/api/metadata-fixer/runs").json()["runs"]
    assert [(r["run_id"], r["changes"], r["pending"]) for r in runs] == [(result["run_id"], 2, 2)]

    res = _request("POST", "/api/metadata-fixer/revert", json={"run_id": result["run_id"]})
    assert res.status_code == 200, res.text
    job = _wait(res.json()["data"]["job_id"])
    assert job["result"]["reverted"] == 2
    assert job["result"]["status"] == fixer_log.RUN_REVERTED
    assert library.tracks["1"]["Title"] == "01 - Intro"
    assert library.tracks["2"]["Title"] == "Daft Punk - One More Time"
    (run,) = _request("GET", "/api/metadata-fixer/runs").json()["runs"]
    assert (run["status"], run["pending"]) == (fixer_log.RUN_REVERTED, 0)


def test_two_fixes_of_one_title_are_composed(library) -> None:
    report = _scan()
    items = _items(report, "3")
    assert {i["rule_id"] for i in items} == {4, 6}
    job = _wait(
        _request("POST", "/api/metadata-fixer/apply", json={"items": items}).json()["data"][
            "job_id"
        ]
    )
    assert job["result"]["applied"] == 2
    assert library.tracks["3"]["Title"] == "Don't Stop"
    job = _wait(
        _request(
            "POST", "/api/metadata-fixer/revert", json={"run_id": job["result"]["run_id"]}
        ).json()["data"]["job_id"]
    )
    assert library.tracks["3"]["Title"] == "01 - Don’t Stop"  # noqa: RUF001


def test_a_track_changed_since_the_scan_is_not_written(library) -> None:
    report = _scan()
    library.tracks["1"]["Title"] = "01 - Intro (edited elsewhere)"
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "1")})
    assert res.status_code == 409
    assert "changed_since_scan" in res.json()["detail"]
    assert library.writes == []
    assert _log_rows() == (0, 0)


def test_apply_start_and_result_carry_the_same_skip_list(library) -> None:
    # The route's answer and the job result both repeat the plan's skips; the view's
    # summary (fixerModel.applySummary) must count them once.
    report = _scan()
    library.tracks["1"]["Title"] = "01 - Intro (edited elsewhere)"
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "1", "2")})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["skipped"] == [{"track_id": "1", "reason": "changed_since_scan"}]
    job = _wait(data["job_id"])
    assert job["result"]["skipped"] == data["skipped"]
    assert job["result"]["applied"] == 1


def test_catalogue_number_in_parens_is_stripped_not_taken_as_artist(monkeypatch) -> None:
    # PR #129 review: with an empty artist, rule 1 took "MAU5001" as the Artist and
    # kept rule 8 from stripping it.
    lib = _Library({"7": ("Strobe (MAU5001)", "")})
    monkeypatch.setattr(main, "db", lib)
    report = _scan()
    assert {m["rule_id"] for m in report["matches"]} == {8}
    # an item list naming rule 1 too (an old scan) still plans rule 8 only
    plan = service.plan_fixes(
        lib,
        [
            {"track_id": "7", "rule_id": 1, "before": {"artist": "", "title": "Strobe (MAU5001)"}},
            {"track_id": "7", "rule_id": 8, "before": {"title": "Strobe (MAU5001)"}},
        ],
    )
    assert [(f.rule_id, f.field, f.after_value) for f in plan.fixes] == [(8, "Title", "Strobe")]

    res = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "7")})
    assert _wait(res.json()["data"]["job_id"])["result"]["applied"] == 1
    assert lib.tracks["7"]["Title"] == "Strobe"
    assert lib.tracks["7"]["Artist"] == ""


def test_flag_only_finding_is_not_applicable(library) -> None:
    report = _scan()
    (flag,) = [m for m in report["matches"] if m["key"] == "4:2"]
    item = {"track_id": "4", "rule_id": 2, "before": flag["before"]}
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": [item]})
    assert res.status_code == 409
    assert "not_applicable" in res.json()["detail"]
    assert library.writes == []


def test_more_than_50_tracks_need_the_reviewed_count(library, monkeypatch) -> None:
    rows = {str(i): (f"0{i % 9 + 1} - Song {i}", "A") for i in range(100, 151)}  # 51 tracks
    big = _Library(rows)
    monkeypatch.setattr(main, "db", big)
    items = _items(_scan(), *rows)
    assert len({i["track_id"] for i in items}) == 51

    res = _request("POST", "/api/metadata-fixer/apply", json={"items": items})
    assert res.status_code == 400
    assert "51" in res.json()["detail"]
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": items, "reviewed": 50})
    assert res.status_code == 400
    assert big.writes == []

    res = _request("POST", "/api/metadata-fixer/apply", json={"items": items, "reviewed": 51})
    assert res.status_code == 200, res.text
    assert _wait(res.json()["data"]["job_id"])["result"]["applied"] == 51


def test_apply_409_while_rekordbox_runs(library, monkeypatch) -> None:
    report = _scan()
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: True)
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "1")})
    assert res.status_code == 409
    assert "Rekordbox" in res.json()["detail"]
    assert library.writes == []


def test_second_job_while_one_runs_is_409(library, monkeypatch) -> None:
    report = _scan()
    release = threading.Event()
    real = service.run_apply

    def slow(*args: Any, **kwargs: Any) -> dict[str, Any]:
        release.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "run_apply", slow)
    first = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "1")})
    assert first.status_code == 200
    second = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "2")})
    assert second.status_code == 409
    release.set()
    assert _wait(first.json()["data"]["job_id"])["status"] == "done"


def test_artist_merge_runs_are_neither_listed_nor_reverted(library) -> None:
    fixer_log.init_db()
    merge_run = fixer_log.create_run([], note='{"kind": "artist_merge", "canonical": "X"}')
    assert _request("GET", "/api/metadata-fixer/runs").json()["runs"] == []
    res = _request("POST", "/api/metadata-fixer/revert", json={"run_id": merge_run})
    assert res.status_code == 400
    assert (
        _request("POST", "/api/metadata-fixer/revert", json={"run_id": "nope"}).status_code == 404
    )


def test_unknown_job_is_404() -> None:
    assert _request("GET", "/api/metadata-fixer/jobs/missing").status_code == 404


# ------------------------------------------------------------------ the right library


def _apply(library: _Library, *ids: str) -> dict[str, Any]:
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(_scan(), *ids)})
    assert res.status_code == 200, res.text
    return _wait(res.json()["data"]["job_id"])


def _revert(run_id: str) -> httpx.Response:
    return _request("POST", "/api/metadata-fixer/revert", json={"run_id": run_id})


def _fixed_rows(*ids: str) -> dict[str, dict[str, Any]]:
    """Rows of another library whose tracks hold exactly what the fixer wrote."""
    titles = {"1": "Intro", "2": "One More Time"}
    return {t: {"ID": t, "Title": titles[t], "Artist": ROWS[t][1], "path": None} for t in ids}


@pytest.mark.parametrize(
    ("made_in", "other"),
    [
        (("xml", "a.xml"), ("xml", "b.xml")),
        (("live", "master.db"), ("xml", "a.xml")),
        (("xml", "a.xml"), ("live", "master.db")),
    ],
)
def test_a_run_is_only_reverted_in_the_library_it_was_made_in(library, made_in, other) -> None:
    own = library.tracks
    library.open(*made_in, own)
    run_id = _apply(library, "1", "2")["result"]["run_id"]
    library.open(*other, _fixed_rows("1", "2"))
    library.writes.clear()

    res = _revert(run_id)
    assert res.status_code == 409, res.text
    detail = res.json()["detail"]
    assert "another library" in detail
    # the page turns every 409 that names Rekordbox into "Rekordbox is open"
    assert "rekordbox" not in detail.lower()
    assert made_in[1] not in detail
    assert library.writes == []
    assert library.tracks == _fixed_rows("1", "2")
    (run,) = _request("GET", "/api/metadata-fixer/runs").json()["runs"]
    assert (run["status"], run["pending"]) == (fixer_log.RUN_COMPLETED, 2)

    library.open(*made_in, own)
    res = _revert(run_id)
    assert res.status_code == 200, res.text
    assert _wait(res.json()["data"]["job_id"])["result"]["left"] == 0
    assert own["1"]["Title"] == "01 - Intro"
    assert own["2"]["Title"] == "Daft Punk - One More Time"


def test_the_same_file_written_another_way_is_the_same_library(library, tmp_path) -> None:
    library.open("xml", str(tmp_path / "a.xml"), library.tracks)
    run_id = _apply(library, "1")["result"]["run_id"]
    library.open("xml", str(tmp_path / "sub" / ".." / "a.xml"), library.tracks)
    assert _revert(run_id).status_code == 200


@pytest.mark.parametrize("note", ["", '{"kind": "metadata_fixer", "tracks": 1}'])
def test_a_run_from_before_the_library_was_noted_can_still_be_reverted(library, note) -> None:
    fixer_log.init_db()
    run_id = fixer_log.create_run([4], note=note)
    fixer_log.record_mutation(
        run_id,
        "1",
        4,
        "Title",
        before_value="01 - Intro",
        after_value="Intro",
        before_json={"ID": "1", "Title": "01 - Intro"},
    )
    fixer_log.set_run_status(run_id, fixer_log.RUN_COMPLETED)
    library.tracks["1"]["Title"] = "Intro"
    res = _revert(run_id)
    assert res.status_code == 200, res.text
    assert _wait(res.json()["data"]["job_id"])["result"]["reverted"] == 1
    assert library.tracks["1"]["Title"] == "01 - Intro"


def _hold_job(monkeypatch, name: str) -> threading.Event:
    """Let the job ``name`` start only once the returned event is set."""
    release = threading.Event()
    real = getattr(service, name)

    def held(*args: Any, **kwargs: Any) -> dict[str, Any]:
        assert release.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(service, name, held)
    return release


@pytest.mark.parametrize("replaced", [False, True], ids=["other file", "same file replaced"])
def test_apply_writes_nothing_when_another_library_opens_first(
    library, monkeypatch, replaced
) -> None:
    release = _hold_job(monkeypatch, "run_apply")
    items = _items(_scan(), "1", "2")
    res = _request("POST", "/api/metadata-fixer/apply", json={"items": items})
    other = {t: {"ID": t, "Title": ROWS[t][0], "Artist": ROWS[t][1]} for t in ("1", "2")}
    if replaced:  # an import: same mode, same file, other content
        library.tracks = other
        library.replaced_count += 1
    else:
        library.open("xml", "b.xml", other)
    release.set()
    job = _wait(res.json()["data"]["job_id"])
    assert job["status"] == "error"
    assert "another library" in job["error"].lower()
    assert library.writes == []


def test_revert_writes_nothing_when_another_library_opens_first(library, monkeypatch) -> None:
    own = library.tracks
    run_id = _apply(library, "1", "2")["result"]["run_id"]
    release = _hold_job(monkeypatch, "run_revert")
    res = _revert(run_id)
    library.open("xml", "b.xml", _fixed_rows("1", "2"))
    library.writes.clear()
    release.set()
    job = _wait(res.json()["data"]["job_id"])
    assert job["status"] == "error"
    assert "another library" in job["error"].lower()
    assert library.writes == []

    library.open("live", "master.db", own)
    res = _revert(run_id)
    assert _wait(res.json()["data"]["job_id"])["result"]["reverted"] == 2


def test_revert_of_a_raw_row_never_reaches_another_library(library, monkeypatch) -> None:
    """master.db rows are put back column by column, past ``update_tracks_metadata``."""
    raw_writes: list[str] = []

    def row(tid: str) -> Any:
        title = library.tracks[tid]["Title"]
        return SimpleNamespace(id=tid, title=title, to_dict=lambda: {"title": title})

    def put(item: Any) -> bool:
        raw_writes.append(item.id)
        library.tracks[item.id]["Title"] = item.title
        return True

    library.get_content_by_id, library.update_content = row, put
    own = library.tracks
    run_id = _apply(library, "1", "2")["result"]["run_id"]
    release = _hold_job(monkeypatch, "run_revert")
    res = _revert(run_id)
    other = _fixed_rows("1", "2")
    library.open("xml", "b.xml", other)
    release.set()
    job = _wait(res.json()["data"]["job_id"])
    assert (job["status"], raw_writes) == ("error", [])
    assert other == _fixed_rows("1", "2")

    library.open("live", "master.db", own)
    job = _wait(_revert(run_id).json()["data"]["job_id"])
    assert job["result"]["reverted"] == 2
    assert raw_writes == ["2", "1"]
    assert own["1"]["Title"] == "01 - Intro"


def test_apply_stops_when_another_library_opens_halfway(library) -> None:
    own = library.tracks
    other = {t: {"ID": t, "Title": ROWS[t][0], "Artist": ROWS[t][1]} for t in ("1", "2")}
    library.after_write = lambda: library.open("xml", "b.xml", other)
    job = _apply(library, "1", "2")
    assert job["status"] == "error"
    assert len(library.writes) == 1
    assert {t: r["Title"] for t, r in other.items()} == {t: ROWS[t][0] for t in other}

    # the one change that was made is journalled for the first library and undone there
    library.after_write = lambda: None
    (run,) = _request("GET", "/api/metadata-fixer/runs").json()["runs"]
    assert (run["status"], run["pending"]) == (fixer_log.RUN_FAILED, 1)
    assert _revert(run["run_id"]).status_code == 409
    library.open("live", "master.db", own)
    assert _wait(_revert(run["run_id"]).json()["data"]["job_id"])["result"]["left"] == 0
    assert {t: r["Title"] for t, r in own.items()} == {t: v[0] for t, v in ROWS.items()}


def test_revert_stops_when_another_library_opens_halfway(library, monkeypatch) -> None:
    """The file of the track already put back gets its tags back too; the rest waits."""
    own = library.tracks
    for tid in ("1", "2"):
        own[tid]["path"] = f"{tid}.mp3"
    monkeypatch.setattr(main, "_fixer_write_tags", lambda: True)
    tags: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(applier, "_write_tags", lambda p, u: tags.append((p, dict(u))) or True)
    monkeypatch.setattr(applier, "_file_sha1", lambda p: f"sha-{p}-{len(tags)}")
    monkeypatch.setattr(applier, "_restore_exact", lambda p, sha1: False)
    run_id = _apply(library, "1", "2")["result"]["run_id"]
    tags.clear()
    library.writes.clear()

    other = _fixed_rows("1", "2")
    library.after_write = lambda: library.open("xml", "b.xml", other)
    job = _wait(_revert(run_id).json()["data"]["job_id"])
    assert job["status"] == "error"
    assert len(library.writes) == 1  # newest change first: track 2
    assert other == _fixed_rows("1", "2")
    assert tags == [("2.mp3", {"Title": "Daft Punk - One More Time"})]
    (run,) = _request("GET", "/api/metadata-fixer/runs").json()["runs"]
    assert (run["status"], run["pending"]) == (fixer_log.RUN_REVERT_PARTIAL, 1)

    library.after_write = lambda: None
    library.open("live", "master.db", own)
    assert _wait(_revert(run_id).json()["data"]["job_id"])["result"]["left"] == 0
    assert own["1"]["Title"] == "01 - Intro"


# ----------------------------------------------------------------------- XML mode


def test_xml_rows_with_only_a_lower_case_id_are_scanned_fixed_and_reverted(library) -> None:
    library.mode = "xml"
    for row in library.tracks.values():
        row["id"] = row.pop("ID")
    report = _scan()
    assert report["tracks_scanned"] == len(ROWS)
    assert {m["track_id"] for m in report["matches"]} == {"1", "2", "3", "4", "6"}

    res = _request("POST", "/api/metadata-fixer/apply", json={"items": _items(report, "1", "2")})
    assert res.status_code == 200, res.text
    result = _wait(res.json()["data"]["job_id"])["result"]
    assert result["applied"] == 2 and result["skipped"] == []
    assert library.tracks["1"]["Title"] == "Intro"
    assert library.tracks["2"]["Title"] == "One More Time"
    images = [m["before_json"]["ID"] for m in fixer_log.get_mutations(result["run_id"])]
    assert images == ["1", "2"]

    res = _request("POST", "/api/metadata-fixer/revert", json={"run_id": result["run_id"]})
    assert res.status_code == 200, res.text
    undone = _wait(res.json()["data"]["job_id"])["result"]
    assert undone["reverted"] == 2 and undone["left"] == 0
    assert {tid: (t["Title"], t["Artist"]) for tid, t in library.tracks.items()} == ROWS


# ------------------------------------------- the right library: real XML files, real loads


def _xml(*titles: str) -> bytes:
    tracks = "".join(
        f'<TRACK TrackID="{i}" Name="{t}" Artist="A" Location="file://localhost/C:/m/{i}.mp3"/>'
        for i, t in enumerate(titles, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><DJ_PLAYLISTS Version="1.0.0">'
        f'<COLLECTION Entries="{len(titles)}">{tracks}</COLLECTION>'
        '<PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>'
    ).encode()


@pytest.fixture
def real(monkeypatch, tmp_path) -> Iterator[RekordboxDB]:
    """A real XML library, opened from ``rekordbox.xml`` in an empty folder."""
    monkeypatch.chdir(tmp_path)
    Path("rekordbox.xml").write_bytes(_xml("01 - Intro", "02 - Outro"))
    db = RekordboxDB()
    db.mode = "xml"
    assert db.load_library("rekordbox.xml")
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "_import_waiting_files", lambda: None)
    yield db
    db.xml_db.flush()


def _import(data: bytes) -> None:
    main._replace_and_load_xml(io.BytesIO(data), Path("rekordbox.xml"))


def _new_library(_data: bytes) -> None:
    res = _request("POST", "/api/library/new", json={"replace": True})
    assert res.json()["status"] == "success", res.text


def _titles(db: RekordboxDB) -> list[str]:
    return [t["Title"] for t in db.get_all_tracks()]


@pytest.mark.parametrize("replace", [_import, _new_library], ids=["import", "new library"])
def test_a_replaced_library_is_reverted_in_its_backup_file_only(real, replace) -> None:
    run_id = _apply(real, "1", "2")["result"]["run_id"]
    assert _titles(real) == ["Intro", "Outro"]
    replace(_xml("Intro", "Outro"))  # the new library holds exactly what the fixer wrote
    now = _titles(real)

    res = _revert(run_id)
    assert res.status_code == 409, res.text
    assert 'backup file with "Defined Path"' in res.json()["detail"]
    assert "rekordbox" not in res.json()["detail"].lower()
    assert _titles(real) == now

    (backup,) = Path().glob("rekordbox.backup-*.xml")
    opened = _request("POST", "/api/library/load", json={"path": str(backup)})  # "Defined Path"
    assert opened.json()["status"] == "success", opened.text
    assert _wait(_revert(run_id).json()["data"]["job_id"])["result"]["left"] == 0
    assert _titles(real) == ["01 - Intro", "02 - Outro"]


def test_a_second_import_leaves_the_run_with_the_first_backup(real) -> None:
    run_id = _apply(real, "1")["result"]["run_id"]
    _import(_xml("Intro"))
    (first,) = Path().glob("rekordbox.backup-*.xml")
    _import(_xml("Intro"))
    assert _revert(run_id).status_code == 409
    assert real.load_library(str(first))
    assert _revert(run_id).status_code == 200


def test_a_library_deleted_by_hand_is_not_the_new_one_at_its_place(real) -> None:
    run_id = _apply(real, "1")["result"]["run_id"]
    assert real.xml_db.flush()
    Path("rekordbox.xml").unlink()
    _import(_xml("Intro"))
    assert _revert(run_id).status_code == 409
    assert _titles(real) == ["Intro"]


def test_an_app_that_ends_during_an_import_leaves_the_run_with_the_backup(
    real, monkeypatch
) -> None:
    """The file is swapped before the load, which takes half a minute for a large library."""

    class Killed(BaseException):
        pass

    def killed(*_args: Any) -> bool:
        raise Killed

    run_id = _apply(real, "1", "2")["result"]["run_id"]
    with monkeypatch.context() as m:
        m.setattr(real, "load_library", killed)
        with pytest.raises(Killed):
            _import(_xml("Intro", "Outro"))

    started = RekordboxDB()
    started.mode = "xml"
    assert started.load_library("rekordbox.xml")
    monkeypatch.setattr(main, "db", started)
    assert _revert(run_id).status_code == 409
    assert _titles(started) == ["Intro", "Outro"]

    (backup,) = Path().glob("rekordbox.backup-*.xml")
    assert started.load_library(str(backup))
    assert _wait(_revert(run_id).json()["data"]["job_id"])["result"]["left"] == 0
    assert _titles(started) == ["01 - Intro", "02 - Outro"]
    started.xml_db.flush()


def test_an_import_right_after_the_run_was_read_gets_nothing_written(real, monkeypatch) -> None:
    run_id = _apply(real, "1", "2")["result"]["run_id"]
    read = fixer_log.get_run
    imports = [_xml("Intro", "Outro")]

    def read_then_import(rid: str) -> Any:
        run = read(rid)
        if imports:
            _import(imports.pop())
        return run

    monkeypatch.setattr(fixer_log, "get_run", read_then_import)
    res = _revert(run_id)
    assert not imports
    if res.status_code == 200:
        assert _wait(res.json()["data"]["job_id"])["status"] == "error"
    assert _titles(real) == ["Intro", "Outro"]


@pytest.mark.parametrize("replace", [_import, _new_library], ids=["import", "new library"])
def test_the_runs_move_in_the_lock_hold_that_replaces_the_library(
    real, monkeypatch, replace
) -> None:
    """Let go in between, a revert could find the new library and the old note."""
    move = service.library_replaced
    got_lock: list[bool] = []

    def try_lock() -> None:
        got_lock.append(_db_write_lock.acquire(blocking=False))
        if got_lock[-1]:
            _db_write_lock.release()

    def moved(*args: Any) -> Any:
        other = threading.Thread(target=try_lock)
        other.start()
        other.join(5)
        return move(*args)

    monkeypatch.setattr(service, "library_replaced", moved)
    replace(_xml("Intro"))
    assert got_lock == [False]


@pytest.mark.parametrize("deleted", [False, True], ids=["file there", "file deleted by hand"])
def test_an_import_that_fails_keeps_the_run_with_the_open_library(
    real, monkeypatch, deleted
) -> None:
    run_id = _apply(real, "1")["result"]["run_id"]
    if deleted:  # then there is no backup to put back
        assert real.xml_db.flush()
        Path("rekordbox.xml").unlink()
    with monkeypatch.context() as m:
        m.setattr(real, "load_library", lambda *_a: False)
        with pytest.raises(InvalidLibraryXml):
            _import(_xml("Intro"))
    res = _revert(run_id)
    assert res.status_code == 200, res.text
    assert _wait(res.json()["data"]["job_id"])["result"]["left"] == 0
    assert _titles(real)[0] == "01 - Intro"


def test_an_import_goes_through_when_the_undo_log_cannot_be_written(real, monkeypatch) -> None:
    _apply(real, "1")

    def broken() -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(fixer_log, "_connect", broken)
        _import(_xml("Other"))
    assert _titles(real) == ["Other"]


def test_a_load_that_fails_meanwhile_does_not_end_a_job(real) -> None:
    """A failed load names the new file for a moment; it puts the old one back in its lock."""
    bound = service._BoundLibrary(real, service.open_library(real))
    own = real.xml_db._xml_path
    asked = threading.Thread(target=bound.library_changed)
    with db_lock():
        real.xml_db._xml_path = Path("other.xml")
        asked.start()
        asked.join(0.2)
        real.xml_db._xml_path = own
    asked.join(5)
    assert not asked.is_alive()
    assert bound.refused is False
