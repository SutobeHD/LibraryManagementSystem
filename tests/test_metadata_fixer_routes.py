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
  changed since the scan; artist-merge runs are neither listed nor revertable here.

``main.db`` is a fake library, tag writes are stubbed, the undo log is a throwaway file.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from app import main
from app.main import app
from app.metadata_fixer import applier, service
from app.metadata_fixer import schema as fixer_log
from tests.conftest import TEST_SESSION_TOKEN

_LOOP: asyncio.AbstractEventLoop | None = None


class _Library:
    """The slice of ``RekordboxDB`` the fixer routes use; the cache dict is live."""

    def __init__(self, rows: dict[str, tuple[str, str]]) -> None:
        self.loaded = True
        self.mode = "live"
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
        return True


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
