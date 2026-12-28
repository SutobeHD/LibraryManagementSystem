"""``GET /api/recommend/soundcloud``: finding the seed, ranking, owned tracks, cache, errors.

SoundCloud is a scripted ``requests.get``; an unexpected request fails the test.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import requests

from app import (
    auth,
    download_registry,
    recommender,
    recommender_routes,
    recommender_soundcloud,
    services,
    soundcloud_auth,
)
from app.database import RekordboxDB
from app.main import app
from app.recommender_soundcloud import LibraryMatcher
from app.soundcloud_api import AuthExpiredError, normalize_catalogue_track

TOKEN = "sc-secret-DO-NOT-LOG"
API = "https://api.soundcloud.com"


def get(headers: dict[str, str] | None = None, **params: Any) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            token = {"Authorization": f"Bearer {auth.SESSION_TOKEN}"}
            return await ac.get(
                "/api/recommend/soundcloud",
                params=params,
                headers=token if headers is None else headers,
            )

    return asyncio.run(_go())


def row(tid: str, **kw: Any) -> dict[str, Any]:
    base = {"id": tid, "Title": f"Title {tid}", "Artist": "Nobody", "BPM": 128.0, "Key": "8A"}
    return {**base, "path": f"C:/music/{tid}.mp3", "TotalTime": 300, **kw}


def sc(number: int, title: str = "", user: str = "Uploader", **kw: Any) -> dict[str, Any]:
    raw = {
        "id": number,
        "title": title or f"Related {number}",
        "duration": 300_000,
        "permalink_url": f"https://soundcloud.com/u/{number}",
        "access": "playable",
        "user": {"id": 9, "username": user},
    }
    return {**raw, **kw}


class FakeSoundCloud:
    """Answers by path; a value is the track list, an HTTP status or an exception."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.calls: list[tuple[str, dict[str, Any], str]] = []

    def __call__(self, url: str, headers: Any, params: Any, **_: Any) -> requests.Response:
        self.calls.append((url, dict(params or {}), headers["Authorization"]))
        assert url.startswith(f"{API}/"), url
        answer = self.answers[url.removeprefix(API)]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, requests.Response):
            return answer
        response = requests.Response()
        response.status_code = answer if isinstance(answer, int) else 200
        body = answer if isinstance(answer, str) else json.dumps({"collection": answer})
        response._content = body.encode()
        return response

    def related(self, number: int, answer: Any) -> None:
        self.answers[f"/tracks/soundcloud:tracks:{number}/related"] = answer


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> FakeSoundCloud:
    fake = FakeSoundCloud()
    monkeypatch.setattr("app.soundcloud_api.requests.get", fake)
    monkeypatch.setattr("app.soundcloud_api.time.sleep", lambda _s: None)
    monkeypatch.setattr("app.soundcloud_api._get_proxy", lambda: None)
    monkeypatch.setattr(soundcloud_auth, "get_access_token", lambda **_: TOKEN)
    recommender_soundcloud.cache.clear()
    return fake


@pytest.fixture
def lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cloud: FakeSoundCloud) -> RekordboxDB:
    monkeypatch.setattr(
        services.SettingsManager, "load", staticmethod(lambda: {"hide_streaming": False})
    )
    monkeypatch.setattr(recommender, "log_event", lambda *a: None)
    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "registry.db")
    facade = RekordboxDB()
    facade.mode = "xml"
    facade.xml_db.xml_path = tmp_path / "rekordbox.xml"
    facade.xml_db.tracks = {
        t["id"]: t
        for t in (
            row("stream", path="soundcloud:tracks:100", Genre="Techno"),
            row("file", Title="Overdrive", Artist="Boys Noize"),
            row("own", Title="Starter", Artist="Boys Noize", TotalTime=250),
            row("nokey", Key=None),
        )
    }
    facade.xml_db.loaded = facade.loaded = True
    monkeypatch.setattr(recommender_routes, "db", facade)
    return facade


def _by(user: str, local: str, remote: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The same artist field and uploader on both sides, only the titles differ."""
    return {"Title": local, "Artist": user}, {"title": remote, "user": user}


def ids(r: httpx.Response) -> list[int]:
    assert r.status_code == 200, r.text
    return [int(x["track_id"].removeprefix("soundcloud:tracks:")) for x in r.json()["results"]]


# --- Answer -------------------------------------------------------------------------


def test_requires_session(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    assert get(headers={}, track_id="stream").status_code == 401
    assert cloud.calls == []


def test_answer(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    cloud.related(
        100,
        [
            sc(1),
            sc(100, "The seed itself"),
            sc(2, bpm=128, key_signature="Am", genre="techno", artwork_url="https://a/2.jpg"),
            sc(3, tag_list='acid "hard techno" TECHNO'),
            sc(4),
        ],
    )
    body = get(track_id="stream").json()

    assert cloud.calls == [
        (
            f"{API}/tracks/soundcloud:tracks:100/related",
            {"limit": 50, "linked_partitioning": "true", "access": "playable"},
            f"OAuth {TOKEN}",
        )
    ]
    assert (body["mode"], body["seed"]["id"]) == ("soundcloud", "stream")
    assert (body["seed_sc_id"], body["filtered_count"]) == ("soundcloud:tracks:100", 0)
    assert body["note"] is None
    assert body["results"][0] == {
        "track_id": "soundcloud:tracks:2",
        "title": "Related 2",
        "artist": "Uploader",
        "bpm": 128.0,
        "camelot": "8A",
        "streaming": True,
        "score": 0.8,
        "reasons": [
            "key 8A→8A (same key)",
            "bpm Δ0.0%",
            "genre: techno",
            "SoundCloud related #2",
        ],
        "permalink_url": "https://soundcloud.com/u/2",
        "artwork_url": "https://a/2.jpg",
        "duration_ms": 300_000,
        "genre": "techno",
        "local_track_id": None,
    }
    # A tag counts as genre; without any rule SoundCloud's order stays.
    assert [(r["track_id"][-1], r["score"]) for r in body["results"][1:]] == [
        ("3", 0.15),
        ("1", 0.0),
        ("4", 0.0),
    ]


def test_limit_counts_after_the_owned_tracks(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    owned = sc(1, "Starter", "Boys Noize", duration=250_000)
    cloud.related(100, [owned, *(sc(n) for n in range(2, 9))])
    assert ids(get(track_id="stream", limit=3)) == [2, 3, 4]


@pytest.mark.parametrize("bad", [{"limit": 0}, {"limit": 51}, {"source": "search"}, {}])
def test_bad_parameters(lib: RekordboxDB, cloud: FakeSoundCloud, bad: dict[str, Any]) -> None:
    params = {"track_id": "stream", **bad} if bad else {}
    assert get(**params).status_code == 422
    assert cloud.calls == []


@pytest.mark.parametrize(("tid", "status"), [("gone", 404), ("nokey", 422)])
def test_seed_errors_ask_nothing(
    lib: RekordboxDB, cloud: FakeSoundCloud, tid: str, status: int
) -> None:
    assert get(track_id=tid).status_code == status
    assert cloud.calls == []


def test_event_log(
    lib: RekordboxDB, cloud: FakeSoundCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[Any, ...]] = []
    monkeypatch.setattr(recommender, "log_event", lambda *a: events.append(a))
    cloud.related(100, [sc(1)])
    get(track_id="stream", log_events=False)
    assert events == []
    get(track_id="stream")
    assert [e[:4] for e in events] == [
        ("stream", "soundcloud", "key_first", ["soundcloud:tracks:1"])
    ]


# --- Finding the seed on SoundCloud -------------------------------------------------


def test_seed_downloaded_by_this_app(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    download_registry.init_registry()
    download_registry.register_download(sc_track_id="55", title="t", artist="a")
    download_registry.update_analysis(sc_track_id="55", local_track_id="file")
    cloud.related(55, [sc(1)])
    assert ids(get(track_id="file")) == [1]
    assert len(cloud.calls) == 1


def test_seed_found_by_name(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    cloud.answers["/tracks"] = [
        sc(60, "Overdrive", "Somebody Else"),
        sc(61, "Overdrive (Other Remix)", "Boys Noize"),
        sc(62, "Overdrive", "Boys Noize", duration=30_000),
        sc(63, "Boys Noize - Overdrive (Original Mix)", "Some Label"),
    ]
    cloud.related(63, [sc(1)])
    r = get(track_id="file")
    assert ids(r) == [1]
    assert r.json()["seed_sc_id"] == "soundcloud:tracks:63"
    assert cloud.calls[0][1]["q"] == "Boys Noize Overdrive"


def test_seed_not_on_soundcloud(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    cloud.answers["/tracks"] = [sc(60, "Overdrive", "Somebody Else")]
    for _ in range(2):
        body = get(track_id="file").json()
        assert (body["results"], body["seed_sc_id"]) == ([], None)
        assert body["note"] == "This track was not found on SoundCloud."
    assert len(cloud.calls) == 1  # the miss is kept as well


def test_nothing_to_show(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    cloud.related(100, 404)
    body = get(track_id="stream").json()
    assert (body["results"], body["note"]) == ([], "SoundCloud lists no related tracks.")

    recommender_soundcloud.cache.clear()
    cloud.related(100, [sc(1, "Starter", "Boys Noize", duration=250_000)])
    body = get(track_id="stream").json()
    assert (body["results"], body["filtered_count"]) == ([], 1)
    assert "hide_owned=false" in body["note"]


def test_seed_search_skips_a_label_mate(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    lib.xml_db.tracks["high"] = row("high", Title="High - Original Mix", Artist="Svetec")
    cloud.answers["/tracks"] = [
        sc(64, "Propaganda - Original Mix", "Svetec"),
        sc(65, "Svetec - Propaganda", "Some Label"),
        sc(66, "Svetec - High", "Some Label"),
    ]
    cloud.related(66, [sc(1)])
    assert get(track_id="high").json()["seed_sc_id"] == "soundcloud:tracks:66"


# --- Owned tracks -------------------------------------------------------------------


def test_owned_tracks_can_be_shown(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    cloud.related(
        100,
        [
            sc(1, "Starter", "Boys Noize", duration=250_000),
            sc(2, "Starter", "Somebody Else", duration=250_000),
            sc(3, "Title stream", "Nobody"),  # another upload of the seed
        ],
    )
    hidden = get(track_id="stream")
    assert (ids(hidden), hidden.json()["filtered_count"]) == ([2], 1)
    shown = get(track_id="stream", hide_owned=False)
    assert (ids(shown), shown.json()["filtered_count"]) == ([1, 2], 0)
    assert [r["local_track_id"] for r in shown.json()["results"]] == ["own", None]


def test_a_new_song_of_a_label_is_not_owned(lib: RekordboxDB, cloud: FakeSoundCloud) -> None:
    label = "Techno Germany"
    lib.xml_db.tracks["dance"] = row(
        "dance", Title="David Strasser - Dance Or Die [TG22]", Artist=label
    )
    cloud.related(
        100,
        [
            sc(1, "David Strasser - A Brand New Song [TG99]", label),
            sc(2, "David Strasser - Dance Or Die [TG22]", label),
        ],
    )
    r = get(track_id="stream", hide_owned=False)
    owned = {x["track_id"][-1]: x["local_track_id"] for x in r.json()["results"]}
    assert owned == {"1": None, "2": "dance"}
    assert ids(get(track_id="stream")) == [1]


def test_a_download_is_owned_while_its_track_exists(
    lib: RekordboxDB, cloud: FakeSoundCloud
) -> None:
    download_registry.init_registry()
    for number, tid in (("1", "own"), ("2", "deleted")):
        download_registry.register_download(sc_track_id=number, title="t", artist="a")
        download_registry.update_analysis(sc_track_id=number, local_track_id=tid)
    cloud.related(100, [sc(1), sc(2)])
    assert ids(get(track_id="stream")) == [2]


@pytest.mark.parametrize(
    ("local", "remote", "same"),
    [
        ({}, {}, True),
        ({}, {"title": "Boys Noize - Overdrive (Extended Mix)", "user": "A Label"}, True),
        ({}, {"title": "Overdrvie Mode", "user": "Boys Noize"}, False),
        ({"Title": "Overdrive Machine Gun"}, {"title": "Overdrive Machine Gun!"}, True),
        ({"Title": "Night Part 1"}, {"title": "Night Part 2"}, False),
        ({}, {"user": "Somebody Else"}, False),
        ({}, {"title": "Overdrive (Other Remix)"}, False),
        ({}, {"duration": 320_000}, False),
        ({"TotalTime": 0}, {"duration": 320_000}, True),
        ({"Artist": "Någon, Boys Noize"}, {}, True),
        (
            {"Title": "Overdrive (Extended Mix)", "Artist": "Someone, Extended Mix"},
            {"title": "Overdrive (Extended Mix)", "user": "Foreign"},
            False,
        ),
        ({"Artist": ""}, {"duration": 302_000}, True),
        ({"Artist": ""}, {"duration": 306_000}, False),
        ({"Artist": "", "TotalTime": 0}, {}, False),
        ({"Artist": "X"}, {"title": "Overdrive", "user": "x"}, False),
        ({"Title": "Other", "ISRC": "US-RC1-17-07839"}, {"isrc": "USRC11707839"}, True),
        ({"Title": "Other", "path": "soundcloud:tracks:7"}, {}, True),
        ({"Title": None, "Artist": None}, {}, False),
        # A shared artist prefix or version suffix is not the song.
        (*_by("Some Label", "Boys Noize - Foo", "Boys Noize - Bar"), False),
        (*_by("Some Label", "Boys Noize - Foo [AB1]", "Boys Noize - Foo [CD2]"), True),
        (*_by("Some Label", "Premiere: Boys Noize - Foo", "Boys Noize - Foo"), True),
        (*_by("Some Label", "Somebody - Intro", "Boys Noize - Intro"), False),
        (*_by("Boys Noize", "Foo - Original Mix", "Bar - Original Mix"), False),
        (*_by("Boys Noize", "Foo - Original Mix", "Foo"), True),
        (*_by("Boys Noize", "Foo - Other Remix", "Bar - Other Remix"), False),
        (*_by("Boys Noize", "Foo - Other Remix", "Foo (Other Remix) [FREE DL]"), True),
        (*_by("Boys Noize", "Foo - Other Remix", "Foo"), False),
        (*_by("Boys Noize", "Foo (Other Mix)", "Foo"), False),
        (*_by("Boys Noize", "Boys Noize - Original Mix", "Boys Noize - Original Mix"), False),
        (*_by("Boys Noize", "Free DL", "Free DL"), False),
        (*_by("Boys Noize", "1979", "1979"), True),
        (*_by("Boys Noize", "Dance With Me", "Dance With You"), False),
        (*_by("Boys Noize", "Foo (Part 1)", "Foo (Part 2)"), False),
        (*_by("Boys Noize", "One Long Summer Night 1", "One Long Summer Night 2"), False),
        (
            {"Title": "Bar", "Artist": "Boys Noize, Other"},
            {"title": "Boys Noize - Foo", "user": "Some Label"},
            False,
        ),
        (
            {"Title": "Boys Noize - Bar", "Artist": "Boys Noize, Other"},
            {"title": "Boys Noize - Foo", "user": "Some Label"},
            False,
        ),
        (
            {"Title": "Bar", "Artist": "Boys Noize, Other"},
            {"title": "Boys Noize \u2013 Bar", "user": "Some Label"},
            True,
        ),
    ],
)
def test_same_recording(local: dict[str, Any], remote: dict[str, Any], same: bool) -> None:
    track = row("1", **{"Title": "Overdrive", "Artist": "Boys Noize", **local})
    other = normalize_catalogue_track(
        sc(7, **{"title": "Overdrive", "user": "Boys Noize", **remote})
    )
    assert other is not None
    assert LibraryMatcher({"1": track}).find(other) == ("1" if same else None)


# --- Cache --------------------------------------------------------------------------


def test_answers_are_kept_for_five_minutes(
    lib: RekordboxDB, cloud: FakeSoundCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(recommender_soundcloud.time, "monotonic", lambda: now[0])
    cloud.answers["/tracks"] = [sc(63, "Overdrive", "Boys Noize")]
    cloud.related(63, [sc(1), sc(2)])
    assert ids(get(track_id="file")) == [1, 2]
    now[0] += 299
    assert ids(get(track_id="file", limit=1)) == [1]
    assert len(cloud.calls) == 2
    now[0] += 2
    get(track_id="file")
    assert len(cloud.calls) == 4
    assert TOKEN not in repr(recommender_soundcloud.cache._entries)


def test_cache_stays_small() -> None:
    cache = recommender_soundcloud._Cache()
    for n in range(recommender_soundcloud.CACHE_MAX_ENTRIES + 5):
        cache.put(n, None)
    assert len(cache._entries) == recommender_soundcloud.CACHE_MAX_ENTRIES
    assert cache.get(4) is None
    assert cache.get(5) == (None,)


# --- Login and failures -------------------------------------------------------------


def test_not_connected_is_no_401(
    lib: RekordboxDB, cloud: FakeSoundCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app answers a 401 with its login flow; this route must never open it."""
    cloud.related(100, [sc(1)])
    assert ids(get(track_id="stream")) == [1]
    monkeypatch.setattr(soundcloud_auth, "get_access_token", lambda **_: None)
    r = get(track_id="stream")  # not from the cache either
    assert r.status_code == 503
    assert "not connected" in r.json()["detail"]
    assert len(cloud.calls) == 1


def test_rejected_token_is_refreshed_once(
    lib: RekordboxDB, cloud: FakeSoundCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    refreshed: list[str] = []

    def _refresh(*, stale_token: str) -> str:
        refreshed.append(stale_token)
        return "second"

    monkeypatch.setattr(soundcloud_auth, "refresh", _refresh)
    cloud.related(100, 401)
    assert get(track_id="stream").status_code == 503
    assert refreshed == [TOKEN]
    assert [c[2] for c in cloud.calls] == [f"OAuth {TOKEN}", "OAuth second"]


@pytest.mark.parametrize(
    ("answer", "status", "text"),
    [
        (429, 429, "no more requests"),
        (500, 503, "does not answer"),
        ("<html>", 503, "does not answer"),
        (requests.ConnectionError(f"boom {TOKEN}"), 503, "does not answer"),
    ],
)
def test_failures_are_readable_and_not_kept(
    lib: RekordboxDB,
    cloud: FakeSoundCloud,
    caplog: pytest.LogCaptureFixture,
    answer: Any,
    status: int,
    text: str,
) -> None:
    cloud.related(100, answer)
    with caplog.at_level(logging.INFO, logger="APP_MAIN"):
        r = get(track_id="stream")
    assert (r.status_code, text in r.json()["detail"]) == (status, True)
    lines = [m for m in caplog.messages if m.startswith("recommender.")]
    assert len(lines) == 1
    assert "sc_fetch_fail seed_id=stream err_type=" in lines[0]
    assert TOKEN not in lines[0] + r.text
    cloud.related(100, [sc(1)])
    assert ids(get(track_id="stream")) == [1]


@pytest.mark.parametrize(("tid", "path"), [("stream", None), ("file", "/tracks")])
def test_a_rate_limit_is_told_at_once(
    lib: RekordboxDB,
    cloud: FakeSoundCloud,
    monkeypatch: pytest.MonkeyPatch,
    tid: str,
    path: str | None,
) -> None:
    """SoundCloud may name a reset an hour away; the request must not sit it out."""
    reset = time.strftime("%Y/%m/%d %H:%M:%S +0000", time.gmtime(time.time() + 3600))
    limited = requests.Response()
    limited.status_code = 429
    limited._content = json.dumps({"errors": [{"meta": {"reset_time": reset}}]}).encode()
    sleeps: list[float] = []
    monkeypatch.setattr("app.soundcloud_api.time.sleep", sleeps.append)
    cloud.answers[path or "/tracks/soundcloud:tracks:100/related"] = limited
    r = get(track_id=tid)
    assert (r.status_code, "no more requests" in r.json()["detail"]) == (429, True)
    assert sum(sleeps) <= 2
    assert len(cloud.calls) == 1


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (soundcloud_auth.TransientRefreshError("down"), "does not answer"),
        (AuthExpiredError("rejected"), "expired"),
    ],
)
def test_token_refresh_failures(
    lib: RekordboxDB,
    cloud: FakeSoundCloud,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    text: str,
) -> None:
    def _fail(**_: Any) -> str:
        raise error

    monkeypatch.setattr(soundcloud_auth, "get_access_token", _fail)
    r = get(track_id="stream")
    assert (r.status_code, text in r.json()["detail"]) == (503, True)
    assert cloud.calls == []
