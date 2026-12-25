"""``/api/xml/clean/*``: scan, preview, write as background jobs; the open library stays."""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.main as main
from app.xml_cleaner import audio_twins, defects, routes, service
from tests import xml_cleaner_fixture as fx


class Client:
    """Synchronous calls into the app (the pinned starlette's TestClient needs an older httpx)."""

    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = headers or {}

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        async def _go() -> httpx.Response:
            transport = httpx.ASGITransport(app=main.app, client=("127.0.0.1", 12345))
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                return await ac.request(method, url, headers=self.headers, **kwargs)

        return asyncio.run(_go())

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def delete(self, url: str) -> httpx.Response:
        return self.request("DELETE", url)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]) -> Client:
    cleaner = service.XmlCleaner(tmp_path / "work", tmp_path / "out")
    monkeypatch.setattr(routes, "cleaner", cleaner)
    find = audio_twins.find

    def fake_find(*args: Any) -> None:
        find(*args, cache_path=tmp_path / "fp.db", fingerprint_fn=fx.fake_fingerprint)

    monkeypatch.setattr(audio_twins, "find", fake_find)

    def never(*_args: Any, **_kwargs: Any) -> bool:
        raise AssertionError("the cleaner must not load a library")

    monkeypatch.setattr(main.db, "load_library", never)
    return Client(auth_token)


def _finish(client: Client, job: dict[str, Any]) -> dict[str, Any]:
    for _ in range(400):
        job = client.get(f"/api/xml/clean/jobs/{job['job_id']}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.025)
    raise AssertionError(f"job hangs: {job}")


def _start(client: Client, url: str, body: dict[str, Any]) -> dict[str, Any]:
    r = client.post(f"/api/xml/clean/{url}", json=body)
    assert r.status_code == 200, r.text
    return _finish(client, r.json())


def test_scan_preview_write(client: Client, tmp_path: Path) -> None:
    path = fx.build(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    job = _start(client, "scan", {"path": str(path)})
    assert (job["status"], job["error"], job["percent"]) == ("done", None, 100)
    found = job["result"]
    assert {k["kind"]: k["count"] for k in found["kinds"]} == fx.COUNTS
    assert (found["sha256"], found["tracks"], found["playlists"]) == (before, 15, 4)
    assert found["folder"] == str(tmp_path) and not found["uploaded"]
    base = f"scans/{found['scan_id']}"

    page = client.get(
        f"/api/xml/clean/{base}/items", params={"kind": "bad_number", "offset": 4, "limit": 1}
    ).json()
    assert (page["total"], [i["index"] for i in page["items"]]) == (6, [4])
    [twin] = client.get(f"/api/xml/clean/{base}/items", params={"kind": "twin_file"}).json()[
        "items"
    ]
    assert [m["track"] for m in twin["members"]] == [0, 1] and twin["keep"] == 1

    fixes = {k["kind"]: {} for k in found["kinds"] if k["selectable"]}
    numbers = client.post(f"/api/xml/clean/{base}/preview", json={"fixes": fixes}).json()
    assert (numbers["tracks_before"], numbers["tracks_after"]) == (15, 11)

    job = _start(client, f"{base}/write", {"fixes": fixes})
    result = job["result"]
    assert result["path"] == str(tmp_path / "lib-clean.xml") and Path(result["path"]).is_file()
    assert result["summary"] == numbers
    assert {k: v["after_fixable"] for k, v in result["check"].items()} == dict.fromkeys(
        [defects.ILLEGAL_CHAR, *fixes], 0
    )
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before

    assert client.delete(f"/api/xml/clean/{base}").status_code == 200
    assert list((tmp_path / "work").iterdir()) == []
    assert client.post(f"/api/xml/clean/{base}/preview", json={"fixes": {}}).status_code == 404


def test_upload_writes_into_the_export_folder(client: Client, tmp_path: Path) -> None:
    data = fx.build(tmp_path).read_bytes()
    r = client.post(
        "/api/xml/clean/upload",
        files={"file": ("..\\..\\My lib.xml", data, "application/xml")},
        data={"audio": "false"},
    )
    found = _finish(client, r.json())["result"]
    assert (found["name"], found["uploaded"], found["audio_compared"]) == ("My lib.xml", True, None)
    job = _start(client, f"scans/{found['scan_id']}/write", {"fixes": {"duplicate_id": {}}})
    assert job["result"]["path"] == str((tmp_path / "out").resolve() / "My lib-clean.xml")
    assert job["result"]["original"] is None


@pytest.mark.parametrize(
    ("path", "status", "reason"),
    [
        ("lib.xml", 400, "full path"),
        ("{tmp}/music", 400, "full path"),
        ("{tmp}/none.xml", 404, "no such file"),
        ("\\\\server\\share\\lib.xml", 400, "network"),
        ("//server/share/lib.xml", 400, "network"),
    ],
)
def test_bad_paths(client: Client, tmp_path: Path, path: str, status: int, reason: str) -> None:
    r = client.post("/api/xml/clean/scan", json={"path": path.format(tmp=tmp_path)})
    assert (r.status_code, reason in r.json()["detail"]) == (status, True), r.text


def test_truncated_file_fails_with_a_reason(client: Client, tmp_path: Path) -> None:
    path = fx.build(tmp_path)
    path.write_bytes(path.read_bytes()[:3000])
    job = _start(client, "scan", {"path": str(path)})
    assert job["status"] == "failed" and "stops in the middle" in job["error"]


def test_one_job_at_a_time_and_cancel(
    client: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()

    def slow(_report: Any, _stage: Any, cancelled: Any) -> None:
        started.set()
        while not cancelled():
            time.sleep(0.01)
        raise service.Cancelled

    monkeypatch.setattr(audio_twins, "find", slow)
    path = str(fx.build(tmp_path))
    job = client.post("/api/xml/clean/scan", json={"path": path}).json()
    assert started.wait(5)
    assert client.post("/api/xml/clean/scan", json={"path": path}).status_code == 409
    upload = {"file": ("x.xml", b"<a/>", "application/xml")}
    assert client.post("/api/xml/clean/upload", files=upload).status_code == 409
    client.post(f"/api/xml/clean/jobs/{job['job_id']}/cancel")
    assert _finish(client, job)["status"] == "cancelled"


@pytest.mark.parametrize(
    "fixes",
    [
        {"no_artist": {}},
        {"nonsense": {}},
        {"missing_file": {"exclude": [99]}},
        {"twin_file": {"keep": {"0": 7}}},
    ],
)
def test_picks_that_do_not_fit_the_report(
    client: Client, tmp_path: Path, fixes: dict[str, Any]
) -> None:
    found = _start(client, "scan", {"path": str(fx.build(tmp_path))})["result"]
    for action in ("preview", "write"):
        r = client.post(f"/api/xml/clean/scans/{found['scan_id']}/{action}", json={"fixes": fixes})
        assert r.status_code == 422, r.text


def test_every_route_needs_the_session() -> None:
    anonymous = Client()
    calls = [
        ("POST", "scan"),
        ("POST", "upload"),
        ("GET", "jobs/x"),
        ("POST", "jobs/x/cancel"),
        ("GET", "scans/x/items"),
        ("POST", "scans/x/preview"),
        ("POST", "scans/x/write"),
        ("DELETE", "scans/x"),
    ]
    assert len(calls) == len(routes.router.routes)
    for method, url in calls:
        assert anonymous.request(method, f"/api/xml/clean/{url}").status_code in (401, 403), url
