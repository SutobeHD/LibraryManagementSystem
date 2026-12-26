"""One-time repair of AIFF rows with FileType 6 (app/filetype_repair.py) and its routes.

Runs against a fake rbox database: ``get_contents`` hands out copies, only
``update_content`` changes the stored row, as in the real one.
"""

from __future__ import annotations

import asyncio
import copy
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import database, main
from app import filetype_repair as repair
from app import library_format_swap as lfs
from app import phrase_db_writer as snapshots

URL = "/api/library/format-swap/file-type-repair"


def _row(cid: str, path: str, code: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=cid,
        folder_path=path,
        file_type=code,
        title=f"Title {cid}",
        rating=3,
        rb_local_deleted=False,
    )


class FakeDb:
    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = {r.id: r for r in rows}
        self.writes: list[str] = []
        self.fail_on: dict[str, str] = {}
        self.before_write: Callable[[str], None] | None = None
        self.ignore_write: set[str] = set()
        self.unlocked: list[str] = []

    def _note_lock(self, call: str) -> None:
        if not database._db_write_lock._is_owned():
            self.unlocked.append(call)

    def get_contents(self) -> list[SimpleNamespace]:
        return [copy.copy(r) for r in self.rows.values()]

    def get_content_by_id(self, cid: str) -> SimpleNamespace | None:
        self._note_lock(f"read {cid}")
        if self.before_write:
            self.before_write(cid)
        row = self.rows.get(cid)
        return copy.copy(row) if row else None

    def update_content(self, row: SimpleNamespace) -> None:
        self._note_lock(f"write {row.id}")
        if row.id in self.fail_on:
            raise RuntimeError(self.fail_on[row.id])
        self.writes.append(row.id)
        if row.id not in self.ignore_write:
            self.rows[row.id] = copy.copy(row)

    def codes(self) -> dict[str, int]:
        return {i: r.file_type for i, r in self.rows.items()}


OLD_ROWS = ["1", "2", "3", "4"]
START_CODES = {
    "1": 6,
    "2": 6,
    "3": 6,
    "4": 6,
    "5": 12,
    "6": 0,
    "7": 6,
    "8": 19,
    "9": 6,
    "10": 1,
}


def _library() -> list[SimpleNamespace]:
    return [
        _row("1", "C:/music/one.aiff", 6),
        _row("2", "C:/music/TWO.AIFF", 6),
        _row("3", "/Volumes/music/three.aif", 6),
        _row("4", "C:\\music\\four.Aif", 6),
        _row("5", "C:/music/right.aiff", 12),
        _row("6", "C:/music/zero.aiff", 0),
        _row("7", "C:/music/wrong.wav", 6),
        _row("8", "soundcloud:tracks:123", 19),
        _row("9", "C:/music.aiff/no-suffix", 6),
        _row("10", "C:/music/song.mp3", 1),
    ]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """A live library with a fake rbox db, a real file as master.db, Rekordbox closed."""
    root = tmp_path / "backups"
    root.mkdir()
    master = tmp_path / "rb" / "master.db"
    master.parent.mkdir()
    master.write_bytes(b"db")
    fake = FakeDb(_library())
    live = SimpleNamespace(db=fake, tracks={"1": {"Artist": "Artist 1"}})
    monkeypatch.setattr(lfs, "_backup_root", lambda: root)
    monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
    monkeypatch.setattr(repair, "_job", None)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    monkeypatch.setattr(main, "db", SimpleNamespace(mode="live", loaded=True, active_db=live))
    monkeypatch.setattr(main, "_live_master_db_path", lambda: master)
    monkeypatch.setattr(main, "_require_live_master_db", lambda _what: str(master))
    monkeypatch.setattr(main, "_require_live_db", lambda: live)
    return SimpleNamespace(
        fake=fake, live=live, db=str(master), master=master, dir=root / "file-type-repair"
    )


def _wait() -> dict[str, Any]:
    end = time.monotonic() + 10
    while time.monotonic() < end:
        job = repair.current_job()
        if job and job["finished"]:
            return job
        time.sleep(0.005)
    raise AssertionError("the job did not finish")


def _repair(env: SimpleNamespace, limit: int | None = None) -> dict[str, Any]:
    repair.start_repair(env.live, env.db, limit)
    return _wait()


def _undo(env: SimpleNamespace, batch_id: str) -> dict[str, Any]:
    repair.start_undo(env.live, env.db, batch_id)
    return _wait()


def _manifest(env: SimpleNamespace, batch_id: str) -> dict[str, Any]:
    return json.loads((env.dir / f"{batch_id}.json").read_text(encoding="utf-8"))


def _snapshots(env: SimpleNamespace) -> list[Path]:
    return list(env.master.parent.glob(f"master.db{repair.SNAPSHOT_MARKER}*"))


def _request(method: str, url: str, headers: dict[str, str], **kw: Any) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.request(method, url, headers=headers, **kw)

    return asyncio.run(_go())


# ── Scan ──────────────────────────────────────────────────────────────────


def test_scan_counts_only_aiff_rows_with_the_old_code(env: SimpleNamespace) -> None:
    found = repair.scan(env.live)

    assert (found["to_repair"], found["already_right"]) == (4, 1)
    assert [s["id"] for s in found["samples"]] == OLD_ROWS
    assert found["samples"][0] == {
        "id": "1",
        "title": "Title 1",
        "artist": "Artist 1",
        "file_name": "one.aiff",
        "file_type": 6,
    }
    assert found["samples"][3]["file_name"] == "four.Aif"
    # The AIFF row with 0 and the .wav with 6 are reported, not repaired.
    assert found["other_mismatches"] == 2
    assert {s["id"]: s["expected"] for s in found["other_samples"]} == {"6": 12, "7": 11}
    assert env.fake.writes == []


def test_scan_names_at_most_twenty_samples(env: SimpleNamespace) -> None:
    env.fake.rows = {str(i): _row(str(i), f"/m/{i}.aiff", 6) for i in range(30)}

    found = repair.scan(env.live)

    assert found["to_repair"] == 30
    assert len(found["samples"]) == 20


# ── Repair ────────────────────────────────────────────────────────────────


def test_repair_changes_exactly_the_right_rows(env: SimpleNamespace) -> None:
    before = {i: vars(copy.copy(r)) for i, r in env.fake.rows.items()}

    job = _repair(env)

    assert (job["total"], job["changed"], job["skipped"], job["failed"]) == (4, 4, 0, 0)
    assert job["error"] is None and job["aborted"] is False
    assert env.fake.writes == OLD_ROWS
    assert env.fake.codes() == {**START_CODES, "1": 12, "2": 12, "3": 12, "4": 12}
    for i, row in env.fake.rows.items():
        assert {**vars(row), "file_type": 0} == {**before[i], "file_type": 0}
    assert repair.scan(env.live)["to_repair"] == 0
    manifest = _manifest(env, job["batch_id"])
    assert manifest["state"] == "finished"
    assert manifest["rows"] == [{"id": i, "old": 6, "state": "changed"} for i in OLD_ROWS]


def test_every_row_is_read_and_written_under_the_database_lock(env: SimpleNamespace) -> None:
    _undo(env, _repair(env)["batch_id"])

    assert len(env.fake.writes) == 8
    assert env.fake.unlocked == []


def test_the_run_pauses_between_rows_without_the_database_lock(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rbox holds the GIL per write: without the pause the rest of the app stands still."""
    pauses: list[tuple[float, int, bool]] = []

    def sleep(seconds: float) -> None:
        locked = database._db_write_lock._is_owned()
        pauses.append((seconds, len(env.fake.writes), locked))

    monkeypatch.setattr(repair, "time", SimpleNamespace(sleep=sleep))

    _repair(env)

    assert repair.ROW_PAUSE_S > 0
    assert pauses == [(repair.ROW_PAUSE_S, n, False) for n in (1, 2, 3)]


def test_limit_repairs_the_first_rows_and_names_them(env: SimpleNamespace) -> None:
    job = _repair(env, 3)

    assert job["changed"] == 3
    assert job["names"] == ["Title 1", "Title 2", "Title 3"]
    assert env.fake.writes == ["1", "2", "3"]
    assert repair.scan(env.live)["to_repair"] == 1


def test_backup_and_undo_list_exist_before_the_first_write(env: SimpleNamespace) -> None:
    seen: list[tuple[int, list[str]]] = []

    def look(_cid: str) -> None:
        states = [
            r["state"]
            for p in env.dir.glob("*.json")
            for r in json.loads(p.read_text(encoding="utf-8"))["rows"]
        ]
        seen.append((len(_snapshots(env)), states))

    env.fake.before_write = look
    _repair(env)

    assert seen[0] == (1, ["planned"] * 4)


def test_failed_backup_writes_nothing(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(snapshots.shutil, "copy2", full)

    with pytest.raises(repair.BackupFailed, match="Nothing was changed"):
        repair.start_repair(env.live, env.db)

    assert env.fake.writes == []
    assert not env.dir.exists()
    assert repair.current_job() is None
    assert lfs._engine_lock.acquire(timeout=5)
    lfs._engine_lock.release()


def test_failed_undo_list_writes_nothing(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_manifest: dict[str, Any]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(repair, "_save", full)

    with pytest.raises(repair.BackupFailed, match="Nothing was changed"):
        repair.start_repair(env.live, env.db)

    assert env.fake.writes == []


def test_undo_list_is_saved_again_when_a_scanner_holds_it(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, tries = Path.replace, []

    def held_twice(self: Path, target: Any) -> Path:
        tries.append(self)
        if len(tries) <= 2:
            raise PermissionError("held open")
        return real(self, target)

    monkeypatch.setattr(repair, "_REPLACE_RETRY_S", 0)
    monkeypatch.setattr(Path, "replace", held_twice)

    job = _repair(env)

    assert job["changed"] == 4
    assert _manifest(env, job["batch_id"])["state"] == "finished"


def test_one_failing_row_does_not_stop_the_others(env: SimpleNamespace) -> None:
    env.fake.fail_on["2"] = "constraint"

    job = _repair(env)

    assert (job["changed"], job["skipped"], job["failed"]) == (3, 0, 1)
    assert [p["id"] for p in job["problems"]] == ["2"]
    assert "constraint" in job["problems"][0]["reason"]
    assert env.fake.codes()["2"] == 6
    assert env.fake.codes()["4"] == 12
    assert [r["state"] for r in _manifest(env, job["batch_id"])["rows"]] == [
        "changed",
        "failed",
        "changed",
        "changed",
    ]


def test_row_that_reads_back_wrong_counts_as_failed(env: SimpleNamespace) -> None:
    env.fake.ignore_write.add("3")

    job = _repair(env)

    assert (job["changed"], job["failed"]) == (3, 1)
    assert "reads back as type code 6" in job["problems"][0]["reason"]


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: setattr(rows["2"], "file_type", 11),
        lambda rows: setattr(rows["2"], "folder_path", "C:/music/two.wav"),
        lambda rows: setattr(rows["2"], "rb_local_deleted", True),
        lambda rows: rows.pop("2"),
    ],
    ids=["other code", "other file", "deleted", "gone"],
)
def test_row_changed_between_scan_and_write_is_left_alone(
    env: SimpleNamespace, change: Callable[[dict[str, Any]], None]
) -> None:
    def interfere(cid: str) -> None:
        if cid == "2":
            env.fake.before_write = None
            change(env.fake.rows)

    env.fake.before_write = interfere

    job = _repair(env)

    assert (job["changed"], job["skipped"], job["failed"]) == (3, 1, 0)
    assert [p["id"] for p in job["problems"]] == ["2"]
    assert env.fake.writes == ["1", "3", "4"]


def test_rekordbox_opened_during_the_run_stops_it(env: SimpleNamespace) -> None:
    env.fake.fail_on["3"] = "Rekordbox is running (pid 1)"

    job = _repair(env)

    assert job["aborted"] is True
    assert job["changed"] == 2
    manifest = _manifest(env, job["batch_id"])
    assert manifest["state"] == "aborted"
    assert [r["state"] for r in manifest["rows"]] == ["changed"] * 2 + ["not_reached"] * 2
    env.fake.fail_on.clear()
    assert _undo(env, job["batch_id"])["changed"] == 2
    assert env.fake.codes() == START_CODES


def test_nothing_to_repair_is_refused(env: SimpleNamespace) -> None:
    _repair(env)
    backups = len(_snapshots(env))

    with pytest.raises(repair.RepairError, match="No AIFF track"):
        repair.start_repair(env.live, env.db)

    assert len(_snapshots(env)) == backups


def test_second_start_and_running_conversion_are_refused(env: SimpleNamespace) -> None:
    go = threading.Event()
    env.fake.before_write = lambda _cid: go.wait(10) and None
    repair.start_repair(env.live, env.db)
    try:
        with pytest.raises(repair.RepairError, match="already running"):
            repair.start_repair(env.live, env.db)
    finally:
        go.set()
    _wait()

    with lfs._engine_lock, pytest.raises(repair.RepairError, match="format conversion"):
        repair.start_undo(env.live, env.db, repair.last_batch(env.live, env.db)["id"])


# ── Undo ──────────────────────────────────────────────────────────────────


def test_undo_restores_every_row_once(env: SimpleNamespace) -> None:
    batch = _repair(env)["batch_id"]
    assert repair.last_batch(env.live, env.db) == {
        "id": batch,
        "created_at": _manifest(env, batch)["created_at"],
        "count": 4,
        "can_undo": True,
        "undone": False,
    }

    job = _undo(env, batch)

    assert (job["kind"], job["changed"], job["skipped"], job["failed"]) == ("undo", 4, 0, 0)
    assert env.fake.codes() == START_CODES
    assert len(_snapshots(env)) == 2
    last = repair.last_batch(env.live, env.db)
    assert (last["can_undo"], last["undone"]) == (False, True)
    writes = len(env.fake.writes)
    with pytest.raises(repair.RepairError, match="already undone"):
        repair.start_undo(env.live, env.db, batch)
    assert len(env.fake.writes) == writes


def test_undo_leaves_rows_alone_that_changed_since(env: SimpleNamespace) -> None:
    batch = _repair(env)["batch_id"]
    env.fake.rows["1"].file_type = 11
    env.fake.rows["2"].folder_path = "C:/music/two.wav"

    job = _undo(env, batch)

    assert (job["changed"], job["skipped"]) == (2, 2)
    assert env.fake.codes() == {**START_CODES, "1": 11, "2": 12}


def test_failed_undo_row_can_be_undone_again(env: SimpleNamespace) -> None:
    batch = _repair(env)["batch_id"]
    env.fake.fail_on["2"] = "locked"
    assert _undo(env, batch)["failed"] == 1
    assert repair.last_batch(env.live, env.db)["count"] == 1

    env.fake.fail_on.clear()

    assert _undo(env, batch)["changed"] == 1
    assert env.fake.codes() == START_CODES


def test_undo_covers_a_run_that_crashed(env: SimpleNamespace) -> None:
    """Rows are saved in blocks: a written row can still say ``planned``."""
    batch = _repair(env, 3)["batch_id"]
    manifest = _manifest(env, batch)
    manifest["state"] = "running"
    for row in manifest["rows"]:
        row["state"] = "planned"
    (env.dir / f"{batch}.json").write_text(json.dumps(manifest), encoding="utf-8")
    env.fake.rows["3"].file_type = 6  # the crash came before this one
    assert repair.last_batch(env.live, env.db)["count"] == 2

    job = _undo(env, batch)

    # The row the run never reached is not worked on and not reported as skipped.
    assert (job["total"], job["changed"], job["skipped"]) == (2, 2, 0)
    assert env.fake.codes() == START_CODES
    assert repair.last_batch(env.live, env.db)["undone"] is True


def test_undo_of_a_run_that_crashed_before_its_first_write(env: SimpleNamespace) -> None:
    batch = _repair(env, 3)["batch_id"]
    manifest = _manifest(env, batch)
    for row in manifest["rows"]:
        row["state"] = "planned"
        env.fake.rows[row["id"]].file_type = 6
    (env.dir / f"{batch}.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(repair.RepairError, match="already undone"):
        repair.start_undo(env.live, env.db, batch)

    assert repair.last_batch(env.live, env.db)["can_undo"] is False


def test_undo_of_a_crashed_run_leaves_the_rows_of_a_later_run_alone(env: SimpleNamespace) -> None:
    crashed = _repair(env)["batch_id"]
    manifest = _manifest(env, crashed)
    for row in manifest["rows"]:
        row["state"] = "planned"
        if row["id"] != "1":  # the crash came after row 1
            env.fake.rows[row["id"]].file_type = 6
    (env.dir / f"{crashed}.json").write_text(json.dumps(manifest), encoding="utf-8")
    later = _repair(env)
    assert later["changed"] == 3

    job = _undo(env, crashed)

    assert (job["total"], job["changed"]) == (1, 1)
    assert env.fake.codes() == {**START_CODES, "2": 12, "3": 12, "4": 12}
    last = repair.last_batch(env.live, env.db)
    assert (last["id"], last["count"]) == (later["batch_id"], 3)


def test_batch_of_another_library_is_not_offered(env: SimpleNamespace, tmp_path: Path) -> None:
    batch = _repair(env)["batch_id"]
    other = str(tmp_path / "other" / "master.db")

    assert repair.last_batch(env.live, other) is None
    with pytest.raises(repair.RepairError, match="another library"):
        repair.start_undo(env.live, other, batch)


def test_broken_undo_list_does_not_hide_the_older_batch(env: SimpleNamespace) -> None:
    batch = _repair(env)["batch_id"]
    (env.dir / "99990101-000000-000000.json").write_text("[]", encoding="utf-8")

    assert repair.last_batch(env.live, env.db)["id"] == batch


def test_rollback_list_of_the_converter_ignores_repair_batches(env: SimpleNamespace) -> None:
    _repair(env)

    assert lfs.FormatSwapEngine.list_manifests() == []


# ── Routes ────────────────────────────────────────────────────────────────


def test_routes_scan_repair_and_undo(env: SimpleNamespace, auth_token: dict[str, str]) -> None:
    found = _request("GET", URL, auth_token).json()
    assert (found["available"], found["to_repair"], found["last_batch"]) == (True, 4, None)

    started = _request("POST", URL, auth_token, json={"limit": 3})
    assert started.status_code == 200, started.text
    batch = started.json()["job"]["batch_id"]
    _wait()
    job = _request("GET", f"{URL}/job", auth_token).json()["job"]
    assert (job["changed"], job["finished"]) == (3, True)
    assert _request("GET", URL, auth_token).json()["last_batch"]["id"] == batch

    assert _request("POST", f"{URL}/{batch}/undo", auth_token).status_code == 200
    _wait()
    assert env.fake.codes() == START_CODES
    again = _request("POST", f"{URL}/{batch}/undo", auth_token)
    assert again.status_code == 409
    assert "already undone" in again.text


@pytest.mark.parametrize("limit", [0, -1, "x"])
def test_bad_limit_is_rejected(
    env: SimpleNamespace, auth_token: dict[str, str], limit: Any
) -> None:
    assert _request("POST", URL, auth_token, json={"limit": limit}).status_code == 422
    assert env.fake.writes == []


@pytest.mark.parametrize(
    "batch_id",
    [
        "..",
        "../20260101-000000-000000",
        "..\\20260101-000000-000000",
        "a/b",
        "/etc/passwd",
        "C:\\x",
        "20260101-000000-000000\n",
        "20260101-000000-00000\u0660",
        "",
        "20260101-000000-000000",
    ],
)
def test_bad_or_unknown_batch_id(env: SimpleNamespace, batch_id: str) -> None:
    with pytest.raises(repair.UnknownBatch):
        repair.start_undo(env.live, env.db, batch_id)
    assert env.fake.writes == []


@pytest.mark.parametrize("batch_id", ["%2e%2e", "..%2F..%2Fx", "..%5Cx", "20260101-000000-000000"])
def test_bad_or_unknown_batch_id_by_route(
    env: SimpleNamespace, auth_token: dict[str, str], batch_id: str
) -> None:
    assert _request("POST", f"{URL}/{batch_id}/undo", auth_token).status_code in (404, 405)
    assert env.fake.writes == []


def test_rekordbox_open_is_refused(
    env: SimpleNamespace, auth_token: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = _repair(env, 1)["batch_id"]
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: True)

    for url in (URL, f"{URL}/{batch}/undo"):
        r = _request("POST", url, auth_token, json={})
        assert r.status_code == 409, r.text
        assert "Rekordbox" in r.text
    assert env.fake.writes == ["1"]


def test_xml_library(auth_token: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "db", SimpleNamespace(mode="xml", loaded=True, active_db=None))
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)

    assert _request("GET", URL, auth_token).json() == {"available": False}
    for url in (URL, f"{URL}/20260101-000000-000000/undo"):
        r = _request("POST", url, auth_token, json={})
        assert 400 <= r.status_code < 500, r.text
        assert "live" in r.text.lower() or "xml" in r.text.lower()


def test_routes_need_the_session_token(env: SimpleNamespace) -> None:
    for method, url in (
        ("GET", URL),
        ("GET", f"{URL}/job"),
        ("POST", URL),
        ("POST", f"{URL}/20260101-000000-000000/undo"),
    ):
        assert _request(method, url, {}).status_code == 401, url
    assert env.fake.writes == []


# ── Snapshot helper ───────────────────────────────────────────────────────


def test_half_written_snapshot_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A half set would count as the newest generation and push out a good one."""
    master = tmp_path / "master.db"
    master.write_bytes(b"db")
    (tmp_path / "master.db-wal").write_bytes(b"wal")
    real = snapshots.shutil.copy2

    def second_fails(src: str, dst: str) -> Any:
        if str(src).endswith("-wal"):
            Path(dst).write_bytes(b"w")
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(snapshots.shutil, "copy2", second_fails)

    with pytest.raises(OSError, match="disk full"):
        snapshots.backup_master_db(str(master), marker=repair.SNAPSHOT_MARKER)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["master.db", "master.db-wal"]
